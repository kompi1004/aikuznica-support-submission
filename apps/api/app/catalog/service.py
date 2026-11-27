"""Catalog tools backed by the active PostgreSQL snapshot."""

from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb

from ..search_terms import bounded_limit, search_terms
from .licensing import license_issues


ACTIVE = """
    SELECT snapshot_id, snapshot_date, offer_count
    FROM support_data.active_catalog JOIN support_data.catalog_snapshots USING (snapshot_id)
"""

FILTERS = """
    AND (%(vendor)s::text IS NULL OR lower(vendor) = lower(%(vendor)s))
    AND (%(availability)s::boolean IS NULL OR availability = %(availability)s)
    AND (%(params)s::jsonb IS NULL OR params @> %(params)s::jsonb)
"""

GENERIC_NEED_WORDS = {"система", "систему", "решение", "для", "компания", "компании", "организации"}


def filter_values(filters):
    filters = {} if filters is None else filters
    if not isinstance(filters, dict) or filters.keys() - {"vendor", "availability", "params"}:
        raise ValueError("Supported catalog filters are vendor, availability and params")
    vendor, availability, params = (filters.get(name) for name in ("vendor", "availability", "params"))
    if vendor is not None and (not isinstance(vendor, str) or not vendor.strip()):
        raise ValueError("Vendor filter must be nonempty text")
    if availability is not None and type(availability) is not bool:
        raise ValueError("Availability filter must be boolean")
    if params is not None and (not isinstance(params, dict) or any(
        not isinstance(key, str) or not key or not isinstance(value, str) or not value
        for key, value in params.items()
    )):
        raise ValueError("Parameter filters require nonempty text keys and values")
    return {"vendor": vendor.strip() if vendor else None, "availability": availability,
            "params": Jsonb(params) if params else None}


class CatalogSearch:
    def __init__(self, connect):
        self.connect = connect

    async def catalog_ready(self):
        async with self.connect() as connection, connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(ACTIVE)
            snapshot = await cursor.fetchone()
            return bool(snapshot and snapshot[2] > 0)

    async def search_products(self, query, filters=None, limit=10):
        values = {**search_terms(query, GENERIC_NEED_WORDS), **filter_values(filters), "limit": bounded_limit(limit)}
        date, rows = await self._read("""
            WITH terms AS (
                SELECT plainto_tsquery('russian', %(all_terms)s) AS all_terms,
                       to_tsquery('russian', %(any_term)s) AS any_term
            ), exact AS (
                SELECT offer_id, group_id, group_name, name, category_path, url, description, availability, position,
                       offer_id = %(exact)s OR coalesce(lower(vendor_code) = %(exact)s, false) AS exact_offer,
                       CASE WHEN group_id = %(exact)s THEN 110
                            WHEN offer_id = %(exact)s OR lower(vendor_code) = %(exact)s
                                 OR lower(coalesce(group_name, name)) = %(exact)s THEN 100
                            ELSE 90 END AS score, true AS full_match
                FROM support_data.offers
                WHERE snapshot_id = %(snapshot_id)s
                  AND (offer_id = %(exact)s OR group_id = %(exact)s OR lower(vendor_code) = %(exact)s
                       OR lower(coalesce(group_name, name)) = %(exact)s OR lower(vendor) = %(exact)s)
            """ + FILTERS + """
            ), text_matches AS (
                SELECT offer_id, group_id, group_name, name, category_path, url, description, availability, position,
                       false AS exact_offer,
                       CASE WHEN ts_filter(document, '{A}'::"char"[]) @@ all_terms THEN 10 ELSE 0 END
                       + ts_rank_cd(document, any_term, 32) AS score,
                       document @@ all_terms AS full_match
                FROM support_data.offers CROSS JOIN terms
                WHERE snapshot_id = %(snapshot_id)s AND document @@ any_term
                  AND NOT EXISTS (SELECT 1 FROM exact)
            """ + FILTERS + """
            ), scored AS (
                SELECT * FROM exact
                UNION ALL
                SELECT * FROM text_matches
                WHERE full_match OR NOT EXISTS (SELECT 1 FROM text_matches WHERE full_match)
            ), ranked AS (
                SELECT *, row_number() OVER (
                    PARTITION BY group_id IS NULL, coalesce(group_id, offer_id)
                    ORDER BY score DESC, availability DESC NULLS LAST, position
                ) AS choice
                FROM scored
            )
            SELECT group_id, coalesce(group_name, name) AS name, category_path, url,
                   CASE WHEN group_id IS NULL OR exact_offer THEN offer_id END AS offer_id,
                   CASE WHEN group_id IS NULL OR exact_offer THEN left(description, 1200) END AS description
            FROM ranked WHERE choice = 1 ORDER BY score DESC, position LIMIT %(limit)s
            """, values)
        return {"products": rows, "sources": [], "warnings": [] if date else ["catalog_not_ready"],
                "catalog_snapshot": date}

    async def get_product_options(self, group_id=None, offer_id=None, filters=None, limit=10):
        if (group_id is None) == (offer_id is None):
            raise ValueError("Provide exactly one group_id or offer_id")
        if filters is not None and not isinstance(filters, dict):
            raise ValueError("Catalog filters must be an object")
        filters = dict(filters or {})
        required = filters.pop("license_conditions", {})
        limit = bounded_limit(limit)
        values = {**filter_values(filters), "group_id": group_id, "offer_id": offer_id,
                  "limit": None if required and group_id is not None else limit,
                  "prioritize_purchase": bool(required)}
        date, rows = await self._read("""
            SELECT offer_id, group_id, name, vendor, vendor_code, url, price, currency, availability, params,
                   left(description, 1200) AS description
            FROM support_data.offers
            WHERE snapshot_id = %(snapshot_id)s
              AND (group_id = %(group_id)s::text OR offer_id = %(offer_id)s::text)
            """ + FILTERS + """
            ORDER BY CASE WHEN %(prioritize_purchase)s THEN availability END DESC NULLS LAST, position
            LIMIT %(limit)s
            """, values)
        offers, warnings = [], [] if date else ["catalog_not_ready"]
        for row in rows:
            if group_id is not None and license_issues(row, required):
                continue
            row["catalog_snapshot"] = date
            offers.append(row)
            if len(offers) == limit:
                break
        if rows and not offers:
            warnings.append("no_offers_confirmed_against_license_conditions")
        return {"offers": offers, "warnings": warnings, "catalog_snapshot": date}

    async def _read(self, sql, values):
        # The active pointer and rows are read from the same committed snapshot during a refresh.
        async with self.connect() as connection, connection.transaction():
            await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            async with connection.cursor(row_factory=dict_row) as cursor:
                await cursor.execute(ACTIVE)
                snapshot = await cursor.fetchone()
                if not snapshot:
                    return None, []
                await cursor.execute(sql, {**values, "snapshot_id": snapshot["snapshot_id"]})
                return snapshot["snapshot_date"], await cursor.fetchall()
