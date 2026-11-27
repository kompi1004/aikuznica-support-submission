"""Current-turn evidence registry and deterministic card construction."""

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import urlsplit

from ..catalog.licensing import customer_handoff_requirements, license_issues
from .schemas import ToolInputError

UNKNOWN = {"", "другое или отсутствует", "не определено", "не определен", "неизвестно"}
MONEY = re.compile(r"(?:\d[\d\s.,]*\s*(?:₽|руб\w*|rur\b|rub\b|usd\b|eur\b|доллар\w*|евро\b|[$€]))|(?:[$€₽]\s*\d)", re.I)
URL = re.compile(r"https?://\S+", re.I)
PROTECTION_REQUEST = re.compile(r"\bзащит\w*\s+(?:электронн\w*\s+)?(?:почт\w*|файл\w*)(?:\s*[,и]\s*(?:почт\w*|файл\w*))?", re.I)
PROTECTION_FEATURES = {"mail_protection": ("почт", "защита почты"),
                       "file_protection": ("файл", "защита файлов")}
PROTECTION_REMOVED = re.compile(r"\b(?:без|не)\s+$")


def requested_protection(messages):
    features = {}
    for text in messages:
        for match in PROTECTION_REQUEST.finditer(text):
            current = {feature: {"value": label, "evidence_quote": match[0]}
                       for feature, (stem, label) in PROTECTION_FEATURES.items() if stem in match[0].casefold()}
            before = text[max(0, match.start() - 20):match.start()].casefold()
            if PROTECTION_REMOVED.search(before):
                for feature in current:
                    features.pop(feature, None)
            else:
                features.update(current)
    return features


def known(value):
    if isinstance(value, str):
        return None if value.strip().casefold() in UNKNOWN else value.strip()
    return value


def safe_url(value):
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        return value if parts.scheme in {"http", "https"} and parts.hostname and not parts.username and not parts.password else None
    except ValueError:
        return None


def normalize_offer(raw, snapshot):
    for key in ("offer_id", "name"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ToolInputError("invalid_catalog_identity")
    snapshot = raw.get("catalog_snapshot") or snapshot
    if not isinstance(snapshot, str) or not snapshot.strip():
        raise ToolInputError("catalog_snapshot_required")
    price = None
    try:
        number = Decimal(str(raw.get("price")))
        if number.is_finite() and number > 0:
            price = format(number, "f")
    except (InvalidOperation, ValueError):
        pass
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        raise ToolInputError("invalid_catalog_params")
    return {
        "offer_id": raw["offer_id"], "group_id": known(raw.get("group_id")),
        "name": raw["name"], "vendor": known(raw.get("vendor")),
        "url": safe_url(raw.get("url")), "price": price,
        "currency": known(raw.get("currency")),
        "availability": raw.get("availability") if type(raw.get("availability")) is bool else None,
        "params": {key: known(value) for key, value in params.items()},
        "catalog_snapshot": snapshot,
    }


class Evidence:
    def __init__(self, *, license_conditions=None, required_capabilities=None):
        self.offers = {}
        self.sources = {}
        self.offer_sources = {}
        self.license_conditions = license_conditions or {}
        self.license_checks = {}
        self.required_capabilities = required_capabilities or {}
        self.capability_sources = {}
        self.guidance_source_ids = set()

    def ingest(self, name, result):
        """Commit only fully validated results; never partially admit broken data."""
        if not isinstance(result, dict):
            raise ToolInputError("invalid_search_result")
        result = deepcopy(result)
        offers, sources, offer_sources, checks = {}, {}, {}, {}
        if name == "get_product_options":
            if not isinstance(result.get("offers"), list):
                raise ToolInputError("offers_required")
            tool_offers = []
            for raw in result["offers"]:
                offer = normalize_offer(raw, result.get("catalog_snapshot"))
                key = offer["offer_id"]
                source_id = f"catalog:{offer['catalog_snapshot']}:{key}"
                offers[key] = offer
                offer_sources[key] = source_id
                sources[source_id] = {"source_id": source_id, "title": offer["name"],
                                      "url": offer["url"], "service": "store"}
                checks[key] = license_issues(raw, self.license_conditions)
                terms = raw.get("description")
                tool_offers.append({**offer, "license_issues": checks[key],
                                    "catalog_terms": terms[:1200] if isinstance(terms, str) else None})
            result["offers"] = tool_offers
            result["sources"] = list(sources.values())
        elif name == "search_products":
            if not isinstance(result.get("products"), list):
                raise ToolInputError("products_required")
            self._sources(result.get("sources", []), sources)
        elif name == "search_knowledge":
            if not isinstance(result.get("passages"), list):
                raise ToolInputError("passages_required")
            for passage in result["passages"]:
                if not isinstance(passage.get("text"), str) or not passage["text"].strip():
                    raise ToolInputError("empty_knowledge_passage")
            self._sources(result["passages"], sources)
            for passage in result["passages"]:
                confirmed = passage.get("confirmed_capabilities")
                if isinstance(confirmed, list):
                    self.capability_sources[passage["source_id"]] = passage
        self.offers.update(offers)
        self.sources.update(sources)
        self.offer_sources.update(offer_sources)
        self.license_checks.update(checks)
        return result

    @staticmethod
    def _sources(rows, destination):
        if not isinstance(rows, list):
            raise ToolInputError("invalid_sources")
        for row in rows:
            if not isinstance(row.get("source_id"), str) or not row["source_id"].strip():
                raise ToolInputError("source_id_required")
            destination[row["source_id"]] = {
                "source_id": row["source_id"], "title": row.get("title"),
                "url": safe_url(row.get("url")), "service": row.get("service"),
            }

    def finish(self, args, requirements, user_messages):
        offer_ids = list(dict.fromkeys(args["offer_ids"]))
        source_ids = list(dict.fromkeys(args["source_ids"]))
        if any(key not in self.offers for key in offer_ids):
            raise ToolInputError("offer_must_be_fetched_this_turn")
        if any(key not in self.sources for key in source_ids):
            raise ToolInputError("source_must_be_retrieved_this_turn")
        if args["status"] == "recommendation" and not offer_ids:
            raise ToolInputError("recommendation_requires_offers")
        if args["status"] == "recommendation" and any(self.license_checks[key] for key in offer_ids):
            raise ToolInputError("offer_license_conditions_not_confirmed")
        if args["status"] == "recommendation" and self.required_capabilities:
            for offer_id in offer_ids:
                group = self.offers[offer_id]["group_id"]
                confirmed = set()
                for source_id in source_ids:
                    passage = self.capability_sources.get(source_id)
                    if not passage:
                        continue
                    ids = passage.get("offer_ids")
                    groups = passage.get("group_ids")
                    exact = isinstance(ids, list) and offer_id in ids
                    all_editions = (passage.get("applies_to_all_group_editions") is True
                                    and isinstance(groups, list) and group in groups)
                    if exact or all_editions:
                        confirmed.update(code for code in passage["confirmed_capabilities"] if isinstance(code, str))
                if self.required_capabilities.keys() - confirmed:
                    raise ToolInputError("offer_capabilities_not_confirmed")
        if self.guidance_source_ids and self.guidance_source_ids.isdisjoint(source_ids):
            raise ToolInputError("cite_procedural_guidance")
        if args["status"] == "answer" and not source_ids:
            raise ToolInputError("factual_answer_requires_sources")
        if MONEY.search(args["text"]) or URL.search(args["text"]):
            raise ToolInputError("put_prices_and_links_in_cards_and_sources")
        updated = deepcopy(requirements)
        for change in args["requirement_updates"]:
            if not any(change["evidence_quote"] in text for text in user_messages):
                raise ToolInputError("requirement_requires_customer_quote")
            updated[change["field"]] = {"value": change["value"], "evidence_quote": change["evidence_quote"]}
        for feature in PROTECTION_FEATURES:
            updated.pop(feature, None)
        updated.update(self.required_capabilities)
        updated.update(customer_handoff_requirements(user_messages))
        offers = [deepcopy(self.offers[key]) for key in offer_ids]
        source_ids = list(dict.fromkeys(source_ids + [self.offer_sources[key] for key in offer_ids]))
        status, reason, text = args["status"], args["manager_reason"], args["text"]
        unknown_price = sum(offer["price"] is None or offer["currency"] is None for offer in offers)
        uncertain_availability = any(offer["availability"] is not True for offer in offers)
        if unknown_price or uncertain_availability:
            status = "manager_required"
            notes = []
            if unknown_price:
                scope = "части позиций" if unknown_price < len(offers) else "показанных позиций"
                notes.append(f"Для {scope} нужно уточнить цену у менеджера.")
            if uncertain_availability:
                notes.append("Возможность поставки позиций без подтверждённой доступности уточнит менеджер.")
            note = " ".join(notes)
            reason = f"{reason} {note}" if reason else note
            text += f"\n\n{note}"
        if status == "manager_required" and not reason:
            raise ToolInputError("manager_reason_required")
        if status != "manager_required":
            reason = None
        return {"text": text, "status": status, "offers": offers,
                "sources": [deepcopy(self.sources[key]) for key in source_ids],
                "requirements": updated, "manager_reason": reason}
