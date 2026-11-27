"""Check public source accessibility and literal excerpts, not semantic validity."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from prepare_dataset import ROOT, write_json


class PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ignored = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.ignored += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.ignored:
            self.ignored -= 1

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(data)


def normalized(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().casefold()


def check_quotes(html: str, quotes: list[str]) -> list[dict]:
    parser = PageText()
    parser.feed(html)
    text = normalized(" ".join(parser.parts))
    return [{"quote": quote, "found": bool(normalized(quote)) and normalized(quote) in text} for quote in quotes]


def fetch_source(spec: dict, timeout: float = 12) -> dict:
    url = spec["url"]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Source URL must use HTTPS")
    result = {
        "source_id": spec["source_id"], "url": url, "title": spec["title"],
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope_limit": spec["scope_limit"], "semantic_validation": "not_performed",
    }
    try:
        request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; AIsupportAgentSourceCheck/1.0)"})
        with urlopen(request, timeout=timeout) as response:
            body = response.read(4_000_001)
            result.update(http_status=response.status, final_url=response.url)
            if len(body) > 4_000_000:
                result.update(access_status="response_too_large", quotes=[])
                return result
            content_type = response.headers.get_content_type()
            if content_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
                result.update(access_status="unsupported_content_type", content_type=content_type, quotes=[])
                return result
            html = body.decode(response.headers.get_content_charset() or "utf-8", errors="replace")
            result.update(access_status="retrieved", content_sha256=hashlib.sha256(body).hexdigest(), quotes=check_quotes(html, spec["quotes"]))
    except HTTPError as error:
        result.update(http_status=error.code, access_status="http_error", quotes=[], error=f"HTTP {error.code}")
    except (URLError, TimeoutError, OSError) as error:
        result.update(http_status=None, access_status="network_error", quotes=[], error=str(error))
    # A successful GET or exact substring does not prove the expectation.
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=ROOT / "evals/manual/first_batch/source_check_plan.json")
    parser.add_argument("--output", type=Path, default=ROOT / "evals/manual/first_batch/source_checks.json")
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        sources = list(pool.map(fetch_source, plan["sources"]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, {"method": "HTTPS GET and normalized literal excerpt check; no semantic acceptance", "sources": sources})
    print(json.dumps({"sources": len(sources), "retrieved": sum(s["access_status"] == "retrieved" for s in sources), "literal_matches": sum(q["found"] for s in sources for q in s["quotes"]), "approved_cases": 0}))


if __name__ == "__main__":
    main()
