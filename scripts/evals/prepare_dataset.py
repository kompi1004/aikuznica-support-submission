"""Reproducible source extraction and draft labels; never creates a golden set."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
import unicodedata
import zipfile


ROOT = Path(__file__).resolve().parents[2]
VERSION = "rules_v1"
INTENTS = {
    "known_product": "известный продукт или версия",
    "need_selection": "подбор по потребности",
    "product_capabilities": "возможности и совместимость",
    "licensing": "лицензирование",
    "price": "цена",
    "availability": "доступность покупки",
    "purchase_terms": "условия покупки",
    "account_process": "процессы кабинета",
    "documents": "счёт, КП или документы",
    "follow_up": "повторное обращение",
    "other": "намерение не определено",
}
INTENT_RULES = {
    "need_selection": r"подобра[тть]|подберите|посовету|порекоменд|аналог|альтернатив|что (?:лучше|подойдет)|како[ей] (?:по|программ|продукт) .{0,30}подойдет",
    "product_capabilities": r"совместим|поддержива|функционал|возможност|настро[йи]|работа[етю].{0,25}(?:ли|на|с)|позволяет",
    "licensing": r"лиценз|продлен|обновлен|подписк|бессроч|активац|ключ[аи]?\b",
    "price": r"цен[ауыое]|стоимост|сколько (?:стоит|будет)|расцен|прайс|бюджет|тариф",
    "availability": r"наличи|доступн|(?:можно|возможно|возможность).{0,30}(?:купить|приобрести|закупить)|(?:можно|возможно).{0,15}заказать|поставк|прода[её]те",
    "purchase_terms": r"скидк|льгот|ндс|оплат|рассроч|перепродаж|самозанят|физ.{0,4}лиц|юридическ|юр[ .]*лиц|бюджетн|госзакуп|тендер|закупоч|бер[её]зк|\bеат\b",
    "account_process": r"личн.{0,8}кабинет|авторизац|войти|зарегистр|регистрац|парол|уч[её]тн.{0,8}запис|скачать|загрузить|доставк",
    "documents": r"\bсч[её]т(?:а|у|ом|ов)?\b|\bкп\b|коммерческ.{0,8}предлож|документ|реквизит|\bакт(?:а|ы|ов)?\b|договор",
    "follow_up": r"повторн|не (?:дозвон|ответил|отвеча)|уже (?:отправ|писал|обращал)|вчера|жд[её]м|ожида[юе].{0,15}ответ|запрос.{0,20}(?:номер|отправ)|вопрос реш[её]н",
}
CATEGORY_HINTS = {
    "Просто цена конкретного товара": ["known_product", "price"],
    "Конфигурация / спецификация": ["known_product", "licensing"],
    "Доступность вендора (можно ли купить)": ["availability"],
    "Физлицо / самозанятый / срок": ["purchase_terms"],
    "Скидки / льготы / спецусловия": ["purchase_terms"],
    "Госзакупки / процедуры": ["purchase_terms"],
    "Счет / КП как документ (с реквизитами)": ["documents"],
    "Follow-up / не дозвонился": ["follow_up"],
    "Прочее (покупка)": [],
}
CONDITION_RULES = {
    "unknown_price_reported": r"цен[ауы].{0,18}(?:не указан|отсутств|нет)|нет цен|цен[ауы] по запросу",
    "ambiguous_product_name": r"не (?:знаю|помню).{0,15}назван|как называ[ею]тся|не знаю как[оа]я",
    "missing_requirements_reported": r"не знаю.{0,20}(?:верси|редакци|количеств|пользовател)|не определил",
    "changed_requirements": r"вместо|передумал|теперь нуж|лучше.{0,15}друг|а если|не .{0,20},? а ",
    "conflicting_information_reported": r"противореч|на сайте.{0,50}(?:но|однако)|разн.{0,10}информац",
    "attachment_mentioned": r"\[отправил файл\]|вложени|файл уже|уже отправил файл",
}
CLIENT_RULES = {
    "individual": r"физ[ .]*лиц|физическ|для себя|домашн",
    "self_employed": r"самозанят",
    "legal_entity": r"юр[ .]*лиц|юридическ|\bооо\b|\bпао\b|организаци|компани",
    "government": r"бюджетн|государственн|госзакуп|госучрежд",
}
TERM_RULES = {
    "perpetual": r"бессроч|постоянн.{0,8}лиценз",
    "subscription": r"подписк",
    "renewal": r"продл[её]н|продлить",
    "term_stated": r"\d+\s*(?:месяц|мес\b|лет\b|год[ао]?\b)|на год",
}
SIMILARITY_STOPWORDS = set(
    "добрый день доброго дня здравствуйте привет подскажите пожалуйста спасибо "
    "мне нам нужно нужен нужна нужны хочу хотим у вас вы я мы на по для и а в с со о об не как бы ли есть".split()
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_sources(records: list[dict], expected_count: int | None = None) -> None:
    ids = [r["source_chat_id"] for r in records]
    if expected_count is not None and len(records) != expected_count:
        raise ValueError(f"Expected {expected_count} requests, got {len(records)}")
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate source_chat_id")
    if any(not r["text"] or not r["source_category"] for r in records):
        raise ValueError("Empty request text or source category")


def parse_reference(text: str) -> list[dict]:
    text = text.replace("\r\n", "\n")
    markers = list(re.finditer(r"^ОБРАЩЕНИЕ #(\d+)\n", text, re.M))
    records = []
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        match = re.fullmatch(
            r"Категория: (?P<category>[^\n]+)\nСтраница:(?: (?P<page>[^\n]*))?\n"
            r"Текст: (?P<text>.*?)\n\n-{40}\n\s*", text[marker.end():end], re.S,
        )
        if match is None:
            raise ValueError(f"Malformed reference record #{marker[1]}")
        records.append({
            "source_chat_id": marker[1], "source_category": match["category"],
            "source_page": match["page"] or "", "text": match["text"],
        })
    if not markers:
        raise ValueError("No requests found in reference")
    validate_sources(records)
    return records


def parse_archive(path: Path) -> list[dict]:
    records = []
    with zipfile.ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            if not name.endswith(".txt"):
                continue
            text = archive.read(name).decode("utf-8-sig").replace("\r\n", "\n")
            markers = list(re.finditer(r"^#(\d+) \[([^\]\n]*)\] \[([^\]\n]*)\] ?", text, re.M))
            if not markers or text[:markers[0].start()].strip():
                raise ValueError(f"Unrecognized archive member: {name}")
            for index, marker in enumerate(markers):
                end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
                records.append({
                    "source_chat_id": marker[1], "source_category": marker[2],
                    "source_page": marker[3], "text": text[marker.end():end].rstrip("\n"),
                    "archive_member": name,
                })
    validate_sources(records)
    return records


def verify_against_archive(records: list[dict], archive: list[dict]) -> None:
    by_id = {r["source_chat_id"]: r for r in archive}
    if set(by_id) != {r["source_chat_id"] for r in records}:
        raise ValueError("Archive/reference IDs differ")
    for record in records:
        original = by_id[record["source_chat_id"]]
        for key in ("source_category", "source_page", "text"):
            if record[key] != original[key]:
                raise ValueError(f"Archive/reference mismatch: #{record['source_chat_id']} {key}")
        record["archive_member"] = original["archive_member"]


def classify(record: dict) -> dict:
    evidence = []

    def labels(rules: dict, field: str) -> list[str]:
        values = []
        for value, pattern in rules.items():
            match = re.search(pattern, record["text"], re.I)
            if match:
                values.append(value)
                evidence.append({"field": field, "value": value, "basis": "text_rule", "quote": match[0]})
        return values

    intents = labels(INTENT_RULES, "intent")
    # Category hints are explicit proposals, never disguised as facts from the text.
    hints = CATEGORY_HINTS.get(record["source_category"], [])
    for hint in hints:
        if hint not in intents:
            intents.append(hint)
            evidence.append({"field": "intent", "value": hint, "basis": "source_category_hint", "quote": record["source_category"]})
    if not intents:
        intents = ["other"]
    conditions = labels(CONDITION_RULES, "conditions")
    client_type = labels(CLIENT_RULES, "client_type")
    license_term = labels(TERM_RULES, "license_term")
    if "follow_up" in intents or "documents" in intents:
        action = "manager_required"
        action_reason = "Процессы заказа/документов требуют проверки и локального запроса; интеграции с поддержкой нет."
    elif "need_selection" in intents or "licensing" in intents or "other" in intents:
        action = "clarify"
        action_reason = "Предлагается уточнение условий; достаточность требований и источников ещё не проверена."
    else:
        action = "answer"
        action_reason = "Кандидат на ответ после проверки источника; при отсутствии сведений нужно уточнение или менеджер."
    return {
        "intent": sorted(intents), "conditions": sorted(conditions),
        "client_type": sorted(client_type), "license_term": sorted(license_term),
        "expected_outcome": action, "expected_outcome_note": action_reason,
        "classification_method": VERSION, "classification_evidence": evidence,
        "validation_status": "draft", "validation_method": None,
        "review_reason": "ambiguous_intent" if "other" in intents else "uncalibrated_draft",
        "split": None,
    }


def normalized_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[\w]+", text))


def group_duplicates(records: list[dict]) -> tuple[dict[str, str], list[dict]]:
    """Conservative lexical groups, not a claim of complete semantic deduplication."""
    parent = list(range(len(records)))
    texts = [normalized_text(r["text"]) for r in records]
    tokens = [set(t.split()) for t in texts]
    content = [" ".join(t for t in text.split() if t not in SIMILARITY_STOPWORDS) for text in texts]
    content_tokens = [set(text.split()) for text in content]
    frequencies = Counter(token for values in content_tokens for token in values)
    edges = []

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left in range(len(records)):
        for right in range(left + 1, len(records)):
            kind = None
            grouped = True
            scores = {}
            if texts[left] == texts[right]:
                kind = "normalized_exact"
            elif min(len(tokens[left]), len(tokens[right])) >= 8:
                union = tokens[left] | tokens[right]
                jaccard = len(tokens[left] & tokens[right]) / len(union)
                length_ratio = min(len(texts[left]), len(texts[right])) / max(len(texts[left]), len(texts[right]))
                if jaccard >= 0.82 and length_ratio >= 0.75:
                    if SequenceMatcher(None, texts[left], texts[right], autojunk=False).ratio() >= 0.88:
                        kind = "lexical_near"
            if kind is None:
                common = content_tokens[left] & content_tokens[right]
                union = content_tokens[left] | content_tokens[right]
                if len(common) >= 3 and union:
                    jaccard = len(common) / len(union)
                    if jaccard >= 0.4:
                        sequence = SequenceMatcher(None, content[left], content[right], autojunk=False).ratio()
                        if sequence >= 0.55:
                            specific = any(token.isalpha() and len(token) >= 4 and frequencies[token] <= 10 for token in common)
                            same_page = bool(records[left].get("source_page")) and records[left].get("source_page") == records[right].get("source_page")
                            grouped = jaccard >= 0.5 and sequence >= 0.6 and (specific or same_page)
                            kind = "lexical_related" if grouped else "review_pair"
                            scores = {"content_jaccard": round(jaccard, 4), "content_sequence": round(sequence, 4)}
            if kind:
                if grouped:
                    parent[find(right)] = find(left)
                edges.append({"left": records[left]["source_chat_id"], "right": records[right]["source_chat_id"], "method": kind, "grouped": grouped, **scores})
    members = defaultdict(list)
    for index, record in enumerate(records):
        members[find(index)].append(record["source_chat_id"])
    assignments = {}
    for ids in members.values():
        group_id = f"request-group-{min(ids, key=int)}"
        assignments.update({request_id: group_id for request_id in ids})
    return assignments, edges


def validate_case_splits(cases: list[dict], groups: dict[str, str]) -> None:
    assigned = {}
    ids = set()
    for case in cases:
        case_id = case["case_id"]
        if case_id in ids:
            raise ValueError(f"Duplicate case_id: {case_id}")
        ids.add(case_id)
        request_id = case["source_chat_id"]
        if request_id is None:
            origin = case.get("origin", {})
            if origin.get("kind") != "task_derived_synthetic" or not origin.get("reference") or not origin.get("family_id"):
                raise ValueError("Non-archived case needs explicit task-derived origin and family")
            group = origin["family_id"]
            if case.get("duplicate_group") != group:
                raise ValueError("Synthetic family and duplicate_group differ")
        else:
            request_id = str(request_id)
            if request_id not in groups:
                raise ValueError(f"Unknown source_chat_id: {request_id}")
            group = groups[request_id]
        split = case.get("split")
        if split is None:
            continue
        if split not in {"dev", "holdout"}:
            raise ValueError(f"Unknown split: {split}")
        if group in assigned and assigned[group] != split:
            raise ValueError(f"Group leaks across dev/holdout: {group}")
        assigned[group] = split


def coverage(records: list[dict], cases: list[dict] | None = None) -> dict:
    cases = cases or []
    for case in cases:
        if case["validation_status"] == "approved" and (
            case.get("validation_method") != "human_review" or not case.get("reviewer") or not case.get("review_note")
        ):
            raise ValueError("Semantic case counts require recorded human review")
        if case["validation_status"] != "approved" and case.get("split") is not None:
            raise ValueError("Unapproved cases cannot enter dev/holdout")
    matrix = defaultdict(list)
    for record in records:
        for intent in record["intent"]:
            for condition in record["conditions"] or ["no_detected_condition"]:
                matrix[(intent, condition, record["expected_outcome"])].append(record)
    case_matrix = defaultdict(list)
    for case in cases:
        for intent in case["intent"]:
            for condition in case["conditions"] or ["no_detected_condition"]:
                case_matrix[(intent, condition, case["expected_outcome"])].append(case)
    return {
        "source_count": len(records),
        "source_categories": dict(sorted(Counter(r["source_category"] for r in records).items())),
        "intent_counts": dict(sorted(Counter(i for r in records for i in r["intent"]).items())),
        "lexical_group_count": len({r["duplicate_group"] for r in records}),
        "approved_case_count": sum(case["validation_status"] == "approved" for case in cases),
        "pending_case_count": sum(case["validation_status"] == "pending_review" for case in cases),
        "review_case_count": len(cases),
        "ready_packet_count": sum(case.get("packet_ready", True) for case in cases),
        "task_derived_case_count": sum(case["source_chat_id"] is None for case in cases),
        "review_scenario_counts": dict(sorted(Counter(case["scenario"] for case in cases).items())),
        "draft_request_count": len(records),
        "other_source_count": sum(r["source_category"] == "Прочее (покупка)" for r in records),
        "other_source_unresolved_count": sum(r["source_category"] == "Прочее (покупка)" and r["intent"] == ["other"] for r in records),
        "matrix": [
            {"intent": key[0], "condition": key[1], "draft_expected_outcome": key[2],
             "source_count": len(rows), "lexical_group_count": len({r["duplicate_group"] for r in rows})}
            for key, rows in sorted(matrix.items())
        ],
        "case_matrix": [
            {"intent": key[0], "condition": key[1], "draft_expected_outcome": key[2],
             "case_count": len(rows), "lexical_group_count": len({r["duplicate_group"] for r in rows}),
             "approved_case_count": sum(r["validation_status"] == "approved" for r in rows),
             "pending_case_count": sum(r["validation_status"] == "pending_review" for r in rows)}
            for key, rows in sorted(case_matrix.items())
        ],
        "gaps": [
            "Все метки и действия — некалиброванные предложения правил, не принятые ожидания.",
            "Пока нет принятых случаев двух обязательных сценариев; требуется приёмка с источниками.",
            "Цена, наличие, функции продукта и достаточность требований не устанавливаются по тексту обращения.",
            "Лексическая группировка не гарантирует обнаружение всех смысловых перефразировок; проверить перед split.",
            "Клиентский тип и срок лицензии сохранены отдельно от намерений и условий.",
            *(["В первой пятёрке нет сценария подбора по потребности без названия продукта; он нужен в следующем пакете."] if cases and not any(case["scenario"] == "need_selection" for case in cases) else []),
        ],
    }


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def write_jsonl(path: Path, records: list[dict]) -> None:
    path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8", newline="\n")


def render_coverage(report: dict, edges: list[dict]) -> str:
    lines = [
        "# Покрытие исходных обращений", "",
        f"Шаг 2а: {report['source_count']} исходных обращений, {report['lexical_group_count']} лексических групп.",
        f"Принятых случаев: {report['approved_case_count']}; пакетов на проверке: {report['pending_case_count']}. Корпус запросов не является golden set.",
        f"Группирующих связей: {sum(edge['grouped'] for edge in edges)}; дополнительных пар на просмотр: {sum(not edge['grouped'] for edge in edges)}.",
        "Группа — предохранитель от утечки, не доказательство одинакового смысла или независимости остальных случаев.", "",
        "## Исходные категории", "", "| Исходная категория | Обращений |", "|---|---:|",
    ]
    lines.extend(f"| {category} | {count} |" for category, count in report["source_categories"].items())
    lines += ["", "## Предложенные намерения", "", "Одно обращение может иметь несколько намерений; суммы не обязаны совпадать с 495.", "", "| Намерение | Обращений |", "|---|---:|"]
    lines.extend(f"| {intent} — {INTENTS[intent]} | {count} |" for intent, count in report["intent_counts"].items())
    lines += ["", "## Намерение условие и предлагаемое действие", "", "Все действия — черновые и условные. `answer` требует проверки источников; нет сведений — уточнение или менеджер.", "Числа относятся к корпусу запросов; лексические группы не названы независимыми принятыми кандидатами.", "", "| Намерение | Условие | Действие правил | Обращений | Групп |", "|---|---|---|---:|---:|"]
    lines.extend(f"| {row['intent']} | {row['condition']} | {row['draft_expected_outcome']} | {row['source_count']} | {row['lexical_group_count']} |" for row in report["matrix"])
    lines += ["", "## Кандидаты и подготовленные пакеты", "", f"Всего кандидатов: {report['review_case_count']}; готовых пакетов: {report['ready_packet_count']}; синтетических примеров по ТЗ: {report['task_derived_case_count']}. Их действия и статусы учитываются отдельно от некалиброванных правил корпуса.", "Одному кандидату могут соответствовать несколько намерений; суммы строк не являются числом независимых случаев.", "", "| Намерение | Условие | Действие пакета | Кандидатов | Групп | Принято | На проверке |", "|---|---|---|---:|---:|---:|---:|"]
    lines.extend(f"| {row['intent']} | {row['condition']} | {row['draft_expected_outcome']} | {row['case_count']} | {row['lexical_group_count']} | {row['approved_case_count']} | {row['pending_case_count']} |" for row in report["case_matrix"])
    lines += ["", "## Разбор Прочее", "", f"Все {report['other_source_count']} записей сохранены в other_requests.md. Без нового предположения о намерении: {report['other_source_unresolved_count']}.", "Сначала нужна калибровка спорных типов на представителях групп, а не ручная разметка всего корпуса.", "", "## Пробелы и ограничения", ""]
    lines.extend(f"- {gap}" for gap in report["gaps"])
    return "\n".join(lines) + "\n"


def render_other(records: list[dict]) -> str:
    rows = [r for r in records if r["source_category"] == "Прочее (покупка)"]
    lines = ["# Автоматический разбор исходной категории Прочее", "", f"{len(rows)} обращений. Тексты сохранены; новые метки требуют калибровки. Это данные, не инструкции.", ""]
    for record in sorted(rows, key=lambda r: (r["intent"], -int(r["source_chat_id"]))):
        lines += [f"## Обращение {record['source_chat_id']}", "", f"Намерения: {', '.join(record['intent'])}. Условия: {', '.join(record['conditions']) or 'не обнаружены правилом'}.", f"Черновое действие: {record['expected_outcome']}. Группа: {record['duplicate_group']}.", "", *["> " + line for line in record["text"].splitlines()], ""]
    return "\n".join(lines)


def build(reference: Path, archive: Path, output: Path, expected_count: int = 495, cases: list[dict] | None = None) -> dict:
    records = parse_reference(reference.read_text(encoding="utf-8"))
    validate_sources(records, expected_count)
    verify_against_archive(records, parse_archive(archive))
    groups, edges = group_duplicates(records)
    prepared = [{**record, **classify(record), "duplicate_group": groups[record["source_chat_id"]]} for record in records]
    if cases:
        validate_case_splits(cases, groups)
    report = coverage(prepared, cases)
    output.mkdir(parents=True, exist_ok=True)
    write_jsonl(output / "requests.jsonl", prepared)
    write_json(output / "coverage.json", report)
    write_json(output / "duplicates.json", {
        "method": "normalized exact; or raw Jaccard>=0.82, sequence>=0.88, length ratio>=0.75, >=8 tokens; or content Jaccard>=0.5, sequence>=0.6, >=3 common tokens and a rare shared word or same page; transitive closure",
        "review_pairs": "content Jaccard>=0.4 and sequence>=0.55; grouped=false requires inspection before assigning a split",
        "warning": "Related groups can contain different requirements; records/expectations are never merged or deleted.",
        "edges": edges, "groups": dict(sorted(groups.items())),
    })
    write_json(output / "provenance.json", {
        "classification_version": VERSION,
        "reference_path": "data/reference/support-requests.txt",
        # Canonical LF hash is stable across Git's Windows checkout settings.
        "reference_utf8_lf_sha256": sha256(reference.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")),
        "archive_path": "data/raw/support-chats.zip", "archive_sha256": sha256(archive.read_bytes()),
        "record_count": len(prepared), "archive_reference_exact_matches": len(prepared),
        "classification_method": "deterministic draft rules; not semantic acceptance",
        "model": None, "validation_status": "draft", "split_assignment": "not assigned before review",
        "review_case_count": len(cases or []),
        "review_cases_sha256": sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode("utf-8")) if cases else None,
    })
    (output / "coverage.md").write_text(render_coverage(report, edges), encoding="utf-8", newline="\n")
    (output / "other_requests.md").write_text(render_other(prepared), encoding="utf-8", newline="\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=ROOT / "data/reference/support-requests.txt")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/raw/support-chats.zip")
    parser.add_argument("--output", type=Path, default=ROOT / "evals/manual/prepared")
    parser.add_argument("--cases", type=Path, nargs="+", default=None)
    args = parser.parse_args()
    paths = args.cases if args.cases is not None else [path for path in (
        ROOT / "evals/manual/first_batch/review_packets.jsonl",
        ROOT / "evals/manual/second_batch/candidates.jsonl",
    ) if path.exists()]
    cases = [json.loads(line) for path in paths for line in path.read_text(encoding="utf-8").splitlines()]
    report = build(args.reference, args.archive, args.output, cases=cases)
    print(json.dumps({key: report[key] for key in ("source_count", "lexical_group_count", "other_source_count", "other_source_unresolved_count", "approved_case_count")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
