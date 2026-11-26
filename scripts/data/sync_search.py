"""Initialize or refresh the support search data in PostgreSQL."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import psycopg

from apps.api.app.catalog.importer import import_catalog, import_knowledge, prepare_schema


ROOT = Path(__file__).resolve().parents[2]
FEED_URL = "https://store.softline.ru/feeds/Softline.yml.gz"
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024


class StoreRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc != "store.softline.ru":
            raise ValueError("Catalog redirect leaves store.softline.ru")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_catalog(path):
    opener = build_opener(StoreRedirects())
    request = Request(FEED_URL, headers={"User-Agent": "AIsupport-agent catalog sync"})
    total = 0
    with opener.open(request, timeout=30) as response, path.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValueError("Catalog exceeds the maximum download size")
            output.write(chunk)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    catalog = commands.add_parser("import-catalog")
    catalog.add_argument("path", type=Path, nargs="?", default=ROOT / "data/raw/catalog.xml.gz")
    catalog.add_argument("--expected-count", type=int)
    catalog.add_argument("--minimum-count", type=int, default=1)
    knowledge = commands.add_parser("import-knowledge")
    knowledge.add_argument("path", type=Path, nargs="?", default=ROOT / "data/knowledge/passages.jsonl")
    refresh = commands.add_parser("refresh-catalog")
    refresh.add_argument("--minimum-count", type=int, default=100_000)
    args = parser.parse_args()
    dsn = os.environ.get("SUPPORT_DATA_DSN")
    if not dsn:
        parser.error("Set SUPPORT_DATA_DSN to the server PostgreSQL connection string")

    with psycopg.connect(dsn, autocommit=True) as connection:
        prepare_schema(connection)
        if args.command == "init":
            result = {"schema": "support_data"}
        elif args.command == "import-catalog":
            result = import_catalog(connection, args.path, expected_count=args.expected_count,
                                    minimum_count=args.minimum_count)
        elif args.command == "import-knowledge":
            result = import_knowledge(connection, args.path)
        else:
            with TemporaryDirectory(prefix="support-catalog-") as temporary:
                path = Path(temporary) / "catalog.xml.gz"
                download_catalog(path)
                result = import_catalog(connection, path, minimum_count=args.minimum_count, minimum_ratio=0.85)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
