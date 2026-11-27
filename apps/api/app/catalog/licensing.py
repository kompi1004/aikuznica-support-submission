"""Explicit customer conditions and catalog evidence used to check a license."""

import re


TERM = re.compile(r"\b(бессроч\w*|постоянн\w*|годов\w*|\d{1,2}\s*(?:мес\w*|год\w*|лет)|на\s+(?:два\s+года|(?:один\s+)?год))\b", re.I)
UPDATE_BEFORE = re.compile(r"\bобновлени\w*\s+(?:на\s+)?$")
UPDATE_AFTER = re.compile(r"\s+обновлени\w*\b")
SUPPORT_BEFORE = re.compile(r"\bподдержк\w*\s+(?:на\s+)?$")
MODE = re.compile(r"\b(локальн\w*|сетев\w*)\s+(?:(?:бессроч\w*|постоянн\w*|годов\w*)\s+)?"
                  r"(?:лиценз\w*|вариант\w*)|лиценз\w*[ ,]+(локальн\w*|сетев\w*)", re.I)
PLATFORM = re.compile(r"\b(windows(?:\s+(?:server\s+)?\d{1,4}(?:\.\d+)?)?|linux|macos|mac\s+os)\b", re.I)
KIND = re.compile(r"\b((?:нов\w*|полн\w*|базов\w*)\s+лиценз\w*|полн\w*\s+верси\w*|"
                  r"перв\w*\s+покуп\w*|продлен\w*)\b", re.I)
COUNT = re.compile(r"(?<![\d-])(\d{1,9})\s*(пользовател\w*|рабоч\w*\s+(?:станци\w*|мест\w*)|узл\w*|компьютер\w*|пк|устройств\w*|планшет\w*|кпк|штук\w*|шт\.?|лицензий)\b", re.I)
ARCHITECTURE = re.compile(r"\b(?:ARM64|ARM|aarch64|x86_64)\b", re.I)
PURCHASE_LABELS = {"full": "новая лицензия", "renewal": "продление"}
MINIMUM = re.compile(r"от\s+(\d+)\s*(?:до\s+(\d+)\s*)?шт", re.I)
NODE_RANGE = re.compile(r"к-во узлов\s*:?\s*от\s+(\d+)\s+до\s+(\d+)", re.I)
EXPLICIT_OFFER = re.compile(
    r"\b(?:позици[яиюеи]|номер\s+позиции|карточк[аеуи](?:\s+товара)?|offer_id)\s*[:#№]?\s*(\d{2,12})\b",
    re.I,
)

LABELS = {
    "term": "срок лицензии", "updates": "срок обновлений", "mode": "локальная или сетевая лицензия",
    "kind": "тип лицензии", "platform": "платформа", "users": "количество пользователей",
    "devices": "количество компьютеров или узлов", "order": "размер заказа",
}


def _text(value):
    return value.casefold().replace("ё", "е") if isinstance(value, str) else ""


def _affirmative(text, match):
    return not re.search(r"\b(?:не\s+(?:(?:нужн\w*|подход\w*|более|академическ\w*)\s+)?|"
                         r"нельзя\s+(?:(?:использовать|купить)\s+)?|без\s+)$",
                         text[max(0, match.start()-70):match.start()])


def _term(value):
    value = " ".join(_text(value).split())
    if value.startswith(("бессроч", "постоянн")):
        return "perpetual"
    if value.startswith("годов") or value in {"на год", "на один год"}:
        return 12
    if value == "на два года":
        return 24
    if match := re.match(r"(\d+)\s*(мес|год|лет)", value):
        return int(match[1]) * (1 if match[2] == "мес" else 12)
    return None


def _mode(value):
    return "local" if value.startswith("локальн") else "network"


def _kind(value):
    if "продлен" in value:
        return "renewal"
    if "обновлен" in value:
        return "upgrade"
    if value.startswith(("полн", "нов", "перв", "базов")):
        return "full"
    return None


def _single(values):
    values = {value for value in values if value is not None}
    return next(iter(values)) if len(values) == 1 else None


def _durations(text, *, affirmative=False):
    values = {"term": set(), "updates": set()}
    for match in TERM.finditer(text):
        before = UPDATE_BEFORE.search(text, max(0, match.start() - 55), match.start())
        if affirmative and not _affirmative(text, before or match):
            continue
        if before or UPDATE_AFTER.match(text, match.end()):
            values["updates"].add(_term(match[1]))
        elif not SUPPORT_BEFORE.search(text, max(0, match.start() - 55), match.start()):
            values["term"].add(_term(match[1]))
    return {key: _single(terms) for key, terms in values.items()}


def explicit_offer_id(message):
    return _single(EXPLICIT_OFFER.findall(message))


def _count_field(unit):
    if unit.startswith("пользовател"):
        return "users"
    if unit.startswith(("штук", "шт", "лицензий")):
        return "order"
    return "devices"


def customer_conditions(messages):
    """Use explicit, unambiguous wording. A later stated value replaces an earlier one."""
    result = {}
    for message in messages:
        text = _text(message)
        found = {
            **_durations(text, affirmative=True),
            "mode": _single(_mode(m[1] or m[2]) for m in MODE.finditer(text) if _affirmative(text, m)),
            "kind": _single(_kind(m[1]) for m in KIND.finditer(text) if _affirmative(text, m)),
            "platform": _single(m[1].replace("mac os", "macos")
                                for m in PLATFORM.finditer(text) if _affirmative(text, m)),
        }
        counts = {}
        for match in COUNT.finditer(text):
            if _affirmative(text, match) and not re.search(r"\d\s*[-–—]\s*$", text[:match.start()]):
                counts.setdefault(_count_field(match[2]), set()).add(int(match[1]))
        found.update({field: _single(values) for field, values in counts.items()})
        result.update({field: value for field, value in found.items() if value})
    return result


def customer_handoff_requirements(messages):
    facts = {}
    for message in messages:
        lowered = message.lower()
        options = {
            "devices": {match[1]: match[0] for match in COUNT.finditer(message)
                        if _count_field(match[2].casefold()) == "devices" and _affirmative(lowered, match)
                        and not re.search(r"\d\s*[-–—]\s*$", message[:match.start()])},
            "architecture": {match[0].upper(): match[0] for match in ARCHITECTURE.finditer(message)
                             if _affirmative(lowered, match)},
            "purchase_intent": {PURCHASE_LABELS[kind]: match[0] for match in KIND.finditer(message)
                                if (kind := _kind(_text(match[1]))) in PURCHASE_LABELS and _affirmative(lowered, match)},
        }
        for field, observed in options.items():
            if len(observed) == 1:
                value, quote = next(iter(observed.items()))
                facts[field] = {"value": value, "evidence_quote": quote}
    return facts


def _summary(offer):
    return {label.strip(): value.strip()
            for part in _text(offer.get("description")).split("•")
            for label, separator, value in [part.partition(":")] if separator}


def _term_in(value):
    return _durations(_text(value))["term"]


def _range(match):
    return (int(match[1]), int(match[2]) if match[2] is not None else None) if match else None


def _capacity(value):
    return (1, int(value)) if isinstance(value, str) and value.isdecimal() else None


def _name_capacity(name, field):
    amount = _single(int(match[1]) for match in COUNT.finditer(name)
                     if _count_field(match[2]) == field and re.search(r"(?:\bна\s+|,\s*)$", name[:match.start()]))
    return (1, amount) if amount else None


def _platforms(value):
    return {match[1].replace("mac os", "macos") for match in PLATFORM.finditer(_text(value))}


def license_issues(offer, required):
    """Return mismatches and missing evidence separately, for supported explicit conditions."""
    if not required:
        return []
    params = offer.get("params") or {}
    summary = _summary(offer)
    name = _text(offer.get("name"))
    name_durations = _durations(re.sub(r"\b\d{4}\b", "", name))
    term = _single((_term_in(params.get("Срок действия")), _term_in(summary.get("срок действия"))))
    if not (params.get("Срок действия") or summary.get("срок действия")):
        term = name_durations["term"]
    described = _platforms(summary.get("платформа"))
    parameter = _platforms(params.get("Совместимая архитектура/платформа"))
    platforms = described & parameter if described and parameter else described or parameter
    mode = _single(_mode(m[1] or m[2]) for m in MODE.finditer(name))
    kind = _single((_kind(_text(params.get("Тип лицензии"))), _kind(summary.get("тип лицензии", ""))))
    if not (params.get("Тип лицензии") or summary.get("тип лицензии")):
        kind = _single(_kind(m[1]) for m in KIND.finditer(name))

    known = {
        "term": term, "updates": name_durations["updates"],
        "mode": mode, "kind": kind, "platform": platforms or None,
        "users": (_capacity(params.get("К-во пользователей до")) or _capacity(summary.get("к-во пользователей"))
                  or _name_capacity(name, "users")),
        "devices": (_range(NODE_RANGE.search(_text(offer.get("description")))) or _name_capacity(name, "devices")),
        "order": _range(MINIMUM.search(summary.get("минимальная покупка", ""))),
    }
    issues = []
    for field, expected in required.items():
        actual = known[field]
        if actual is None:
            status = "unknown"
        elif field == "platform":
            compatible = expected in actual or (" " not in expected and any(x.startswith(expected+" ") for x in actual))
            same_family = any(x.split()[0] == expected.split()[0] for x in actual)
            status = "match" if compatible else "unknown" if same_family else "mismatch"
        elif isinstance(actual, tuple):
            status = "match" if expected >= actual[0] and (actual[1] is None or expected <= actual[1]) else "mismatch"
        else:
            status = "match" if expected == actual else "mismatch"
        if status != "match":
            issues.append({"field": LABELS[field], "status": status})
    return issues
