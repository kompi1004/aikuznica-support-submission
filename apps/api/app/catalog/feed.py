"""Stream the YML catalog and preserve raw offer fields beside normalized values."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import gzip
from pathlib import Path
from xml.etree import ElementTree


UNKNOWN = {"", "другое или отсутствует", "не определено", "не определен", "неизвестно"}


def known(value: str | None) -> str | None:
    if value is None:
        return None
    value = " ".join(value.split())
    return None if value.casefold().replace("ё", "е") in UNKNOWN else value


def known_price(raw_price: str | None) -> str | None:
    if not raw_price:
        return None
    try:
        value = Decimal(raw_price)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0 or abs(value.adjusted()) > 20:
        return None
    return format(value, "f")


@dataclass(frozen=True)
class Offer:
    offer_id: str
    group_id: str | None
    group_name: str | None
    name: str
    vendor: str | None
    vendor_code: str | None
    description: str | None
    url: str | None
    price: str | None
    currency: str | None
    availability: bool | None
    params: dict
    category_path: list[str]
    raw: dict


def category_path(categories, leaf):
    result, seen = [], set()
    while leaf in categories:
        if leaf in seen:
            raise ValueError(f"Catalog category cycle at {leaf}")
        seen.add(leaf)
        name, leaf = categories[leaf]
        if name:
            result.append(name)
    return result[::-1]


def parse_offer(element, categories, paths):
    offer_id = known(element.get("id"))
    group_id = known(element.get("group_id") or element.findtext("group_id"))
    name = known(element.findtext("name"))
    vendor = known(element.findtext("vendor"))
    if not name:
        model = known(element.findtext("model"))
        name = " ".join(filter(None, [vendor, model])) if model else None
    if not offer_id or not name:
        raise ValueError("Catalog offer is missing its ID or name")
    category_id = known(element.findtext("categoryId"))
    if category_id not in paths:
        paths[category_id] = category_path(categories, category_id)
    group_name = known(element.get("group_name") or element.findtext("group_name"))
    if group_id and not group_name:
        group_name = categories.get(group_id, (None, None))[0]
    values = defaultdict(set)
    for param in element.findall("param"):
        label, value = known(param.get("name")), known(param.text)
        if label:
            unit = known(param.get("unit"))
            values[label].add(f"{value} {unit}" if value and unit else value)
    params = {label: next(iter(items)) if len(items) == 1 else None for label, items in values.items()}
    raw_price = element.findtext("price")
    available = element.get("available", "").strip().lower()
    raw = {
        "attributes": dict(element.attrib),
        "fields": [{"tag": child.tag, "attributes": dict(child.attrib), "text": child.text}
                   for child in element],
    }
    return Offer(
        offer_id, group_id, group_name, name, vendor, known(element.findtext("vendorCode")),
        known(element.findtext("description")), known(element.findtext("url")), known_price(raw_price),
        known(element.findtext("currencyId")), {"true": True, "false": False}.get(available),
        params, paths[category_id], raw,
    )


def read_feed(path: Path):
    """Yield snapshot date first, then offers. Keeps only the category table in memory."""
    categories, paths, stack = {}, {}, []
    saw_offers = False
    opener = gzip.open if path.name.lower().endswith(".gz") else open
    with opener(path, "rb") as stream:
        for event, node in ElementTree.iterparse(stream, events=("start", "end")):
            if event == "start":
                stack.append(node)
                if len(stack) == 1:
                    snapshot = node.get("date")
                    if node.tag != "yml_catalog" or not snapshot:
                        raise ValueError("Expected dated yml_catalog")
                    if len(snapshot) > 40 or " " not in snapshot and "T" not in snapshot:
                        raise ValueError("Catalog snapshot must include date and time")
                    datetime.fromisoformat(snapshot)
                    yield snapshot
                continue
            parent = stack[-2] if len(stack) > 1 else None
            context = tuple(element.tag for element in stack)
            if context == ("yml_catalog", "shop", "categories", "category"):
                category_id = known(node.get("id"))
                if not category_id or category_id in categories:
                    raise ValueError("Missing or duplicate catalog category ID")
                categories[category_id] = (known(node.text), known(node.get("parentId")))
            elif context == ("yml_catalog", "shop", "offers", "offer"):
                saw_offers = True
                yield parse_offer(node, categories, paths)
            if parent is not None and (len(stack) <= 4):
                parent.remove(node)
            stack.pop()
    if not saw_offers:
        raise ValueError("Catalog has no offers")
