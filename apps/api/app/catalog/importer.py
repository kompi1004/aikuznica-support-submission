"""Transactional data loads for the one PostgreSQL database used by the server."""

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from psycopg.types.json import Jsonb

from .feed import read_feed


SCHEMA_FILE = Path(__file__).with_name("schema.sql")
# Stable lock key shared by catalog and knowledge writers.
IMPORT_LOCK = 63699485


def prepare_schema(connection):
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (IMPORT_LOCK,))
        connection.execute(SCHEMA_FILE.read_text(encoding="utf-8"))


def _wall_time(value):
    # Source label is local wall time. The file provides no common timezone guarantee.
    return datetime.fromisoformat(value).replace(tzinfo=None)


def import_catalog(connection, path: Path, *, expected_count=None, minimum_count=1, minimum_ratio=0):
    if minimum_count < 1 or expected_count is not None and expected_count < minimum_count:
        raise ValueError("Invalid offer count constraints")
    if not 0 <= minimum_ratio <= 1:
        raise ValueError("Minimum catalog ratio must be between zero and one")
    content_hash = sha256()
    with path.open("rb") as raw:
        for chunk in iter(lambda: raw.read(1024 * 1024), b""):
            content_hash.update(chunk)
    digest = content_hash.hexdigest()

    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (IMPORT_LOCK,))
        active = cursor.execute(
            """SELECT s.snapshot_id, s.snapshot_date, s.offer_count
               FROM support_data.active_catalog a JOIN support_data.catalog_snapshots s USING (snapshot_id)"""
        ).fetchone()
        if active:
            minimum_count = max(minimum_count, int(active[2] * minimum_ratio))
        if active and active[0] == digest:
            if active[2] < minimum_count or expected_count is not None and active[2] != expected_count:
                raise ValueError(f"Active catalog has {active[2]} offers; count requirements not met")
            return {"catalog_snapshot": active[1], "offers": active[2], "changed": False}

        feed = read_feed(path)
        try:
            snapshot = next(feed)
            if active and _wall_time(snapshot) < _wall_time(active[1]):
                raise ValueError(f"Catalog snapshot {snapshot} is older than active {active[1]}")
            cursor.execute(
                "INSERT INTO support_data.catalog_snapshots(snapshot_id, snapshot_date) VALUES (%s, %s)",
                (digest, snapshot),
            )
            count = 0
            with cursor.copy("""
                COPY support_data.offers(
                    snapshot_id, position, offer_id, group_id, group_name, name, vendor,
                    vendor_code, description, url, price, currency, availability, params, category_path,
                    raw, category_text
                ) FROM STDIN
            """) as copy:
                for count, offer in enumerate(feed, 1):
                    copy.write_row((
                        digest, count, offer.offer_id, offer.group_id, offer.group_name, offer.name,
                        offer.vendor, offer.vendor_code, offer.description, offer.url, offer.price,
                        offer.currency, offer.availability, Jsonb(offer.params), offer.category_path,
                        Jsonb(offer.raw), " ".join(offer.category_path),
                    ))
        finally:
            feed.close()
        if count < minimum_count or expected_count is not None and count != expected_count:
            raise ValueError(f"Catalog has {count} offers; count requirements not met")
        cursor.execute(
            "UPDATE support_data.catalog_snapshots SET offer_count=%s WHERE snapshot_id=%s", (count, digest),
        )
        cursor.execute(
            """INSERT INTO support_data.active_catalog(singleton, snapshot_id) VALUES (true, %s)
               ON CONFLICT (singleton) DO UPDATE SET snapshot_id=excluded.snapshot_id""", (digest,),
        )
        # Readers in a repeatable-read transaction can still see the committed old snapshot.
        cursor.execute("DELETE FROM support_data.catalog_snapshots WHERE snapshot_id <> %s", (digest,))
        return {"catalog_snapshot": snapshot, "offers": count, "changed": True}


def import_knowledge(connection, path: Path):
    passages = []
    seen = set()
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        required = ("source_id", "url", "title", "service", "text", "retrieved_at")
        if not isinstance(row, dict) or any(not isinstance(row.get(key), str) or not row[key].strip()
                                            for key in required):
            raise ValueError(f"Invalid knowledge passage on line {number}")
        group_ids = row.get("group_ids", [])
        if not isinstance(group_ids, list) or any(not isinstance(value, str) or not value for value in group_ids):
            raise ValueError(f"Invalid product scope on line {number}")
        if row["source_id"] in seen:
            raise ValueError(f"Duplicate knowledge source on line {number}")
        seen.add(row["source_id"])
        datetime.fromisoformat(row["retrieved_at"])
        passages.append((row["source_id"], row["service"], group_ids, row["title"], row["text"], Jsonb(row)))
    if not passages:
        raise ValueError("Knowledge corpus is empty")
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (IMPORT_LOCK,))
        cursor.execute("DELETE FROM support_data.knowledge")
        with cursor.copy("""
            COPY support_data.knowledge(source_id, service, group_ids, title, text, payload) FROM STDIN
        """) as copy:
            for passage in passages:
                copy.write_row(passage)
    return {"passages": len(passages)}
