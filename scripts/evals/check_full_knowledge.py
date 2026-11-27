"""Import the generated full corpus into a chosen test DB and check actual search.

Uses SUPPORT_DATA_DSN. Run only against a test database whose knowledge index may
be replaced. Catalog/chat data are not modified. No model or fake search is used.
"""

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from psycopg import connect
from psycopg_pool import AsyncConnectionPool
from apps.api.app.catalog.importer import import_knowledge
from apps.api.app.knowledge.service import KnowledgeSearch

CHECKS = [
    {"query": "корпоративный доступ заказам компании", "service": "lk", "expected_url": "https://docs.softline.com/ru-ru/lk/corporate-access-get-started", "new_article": True},
    {"query": "как восстановить пароль", "service": "lk", "expected_url": "https://docs.softline.com/ru-ru/lk/lk-password", "new_article": True},
    {"query": "ключи дистрибутивы продукты", "service": "lk", "expected_url": "https://docs.softline.com/ru-ru/lk/fulfillment", "new_article": False},
]


async def check_search(dsn, old_urls):
    results = []
    async with AsyncConnectionPool(dsn, open=False) as pool:
        search = KnowledgeSearch(pool.connection)
        for case in CHECKS:
            response = await search.search_knowledge(case["query"], service=case["service"], limit=10)
            rows = response["passages"]
            urls = {row["url"] for row in rows}
            assert case["expected_url"] in urls, f"Expected source missing for {case['query']}: {sorted(urls)}"
            assert all(row["service"] == "Личный кабинет lk.softline.ru" for row in rows), "Search broadened the service"
            if case["new_article"]:
                assert case["expected_url"] not in old_urls, "This must exercise an article outside the original 14 summaries"
            results.append({**case, "passed": True, "results": [{key: row[key] for key in ("source_id", "url", "service")} for row in rows], "warnings": response["warnings"]})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=ROOT / "data/local/knowledge/full/passages.jsonl")
    parser.add_argument("--output", type=Path, default=ROOT / "data/knowledge/full_search_check.json")
    args = parser.parse_args()
    dsn = os.environ["SUPPORT_DATA_DSN"]
    old_urls = {json.loads(line)["url"] for line in (ROOT / "data/knowledge/passages.jsonl").read_text(encoding="utf-8").splitlines()}
    with connect(dsn, autocommit=True) as connection:
        imported = import_knowledge(connection, args.corpus)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "method": "real PostgreSQL import and KnowledgeSearch; no model",
              "corpus_sha256": hashlib.sha256(args.corpus.read_bytes()).hexdigest(), "import": imported,
              "checks": asyncio.run(check_search(dsn, old_urls)), "semantic_validation": "not_performed", "approved_cases": 0}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"import": imported, "checks_passed": len(report["checks"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
