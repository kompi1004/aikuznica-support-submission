"""Reuse verified knowledge snapshots for literal checks in review packets."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from prepare_corpus import ROOT, allowed, canonical_url, digest, write_json

sys.path.insert(0, str(ROOT / "scripts/evals"))
from check_card_sources import check_quotes


def refresh(review: Path, cache: Path, plan: dict, browser_checks: dict | None = None) -> dict:
    specs = json.loads((review / "source_check_plan.json").read_text(encoding="utf-8"))["sources"]
    checks = json.loads((review / "source_checks.json").read_text(encoding="utf-8"))
    by_id = {row["source_id"]: row for row in checks["sources"]}
    updated = []
    for spec in specs:
        url = canonical_url(spec["url"])
        if not allowed(url, plan):
            continue
        key = digest(url.encode("utf-8"))
        body = (cache / (key + ".html")).read_bytes()
        meta = json.loads((cache / (key + ".json")).read_text(encoding="utf-8"))
        if meta.get("raw_sha256") != digest(body) or meta.get("tls_verification") is not True or meta.get("url") != url or meta.get("status") != "retrieved":
            raise ValueError("Knowledge snapshot hash, URL or TLS metadata mismatch")
        prior = by_id[spec["source_id"]]
        result = {
            "source_id": spec["source_id"], "url": spec["url"], "title": spec["title"],
            "checked_at": meta["retrieved_at"], "scope_limit": spec["scope_limit"],
            "semantic_validation": "not_performed", "http_status": 200,
            "final_url": meta["final_url"], "access_status": "retrieved",
            "content_sha256": digest(body), "quotes": check_quotes(body.decode("utf-8"), spec["quotes"]),
            "transport": "curl_verified_https", "check_method": "Literal check of HTML text; scripts and styles excluded; verified cached snapshot, not a new GET",
        }
        browser = next((row for row in (browser_checks or {}).get("sources", []) if row["source_id"] == spec["source_id"] and canonical_url(row["url"]) == url), None)
        if browser:
            if browser.get("related_collection_snapshot_sha256") == digest(body) and browser.get("quote_visible") is True:
                result["browser_check"] = browser
            else:
                result["browser_check_status"] = "source_snapshot_changed_recheck_required"
        if prior.get("access_status") == "network_error":
            result["previous_check"] = {key: prior[key] for key in ("checked_at", "access_status", "error") if key in prior}
        elif "previous_check" in prior:
            result["previous_check"] = prior["previous_check"]
        by_id[spec["source_id"]] = result
        updated.append(spec["source_id"])
    checks["sources"] = [by_id[row["source_id"]] for row in checks["sources"]]
    checks["method"] = "HTTPS snapshots and literal HTML text checks; per-source transport and original retrieval date; no semantic acceptance"
    write_json(review / "source_checks.json", checks)
    return {"updated_sources": updated, "approved_cases": 0}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, default=ROOT / "evals/manual/second_batch")
    parser.add_argument("--cache", type=Path, default=ROOT / "data/local/knowledge/pages")
    parser.add_argument("--browser-observations", type=Path, default=ROOT / "data/knowledge/browser_checks.json")
    args = parser.parse_args()
    plan = json.loads((ROOT / "data/knowledge/sources.json").read_text(encoding="utf-8"))
    browser_checks = json.loads(args.browser_observations.read_text(encoding="utf-8")) if args.browser_observations.exists() else None
    print(json.dumps(refresh(args.review, args.cache, plan, browser_checks), ensure_ascii=False))


if __name__ == "__main__":
    main()
