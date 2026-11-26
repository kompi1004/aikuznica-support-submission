"""Search approved passages without broadening an explicit service scope."""

from psycopg.rows import tuple_row

from ..search_terms import bounded_limit, search_terms


SERVICES = {
    "Store": ("store.softline.ru", "магазин softline", "интернет-магазин"),
    "Личный кабинет lk.softline.ru": ("lk.softline.ru",),
    "Softline Подписки": ("softline подписки", "subs.softline.ru"),
    "Softline ID": ("softline id", "id.softline.ru"),
}

SHORT_NAMES = {"store": "Store", "lk": "Личный кабинет lk.softline.ru",
               "подписки": "Softline Подписки"}


def identify_scopes(text):
    text = text.lower()
    return [service for service, aliases in SERVICES.items() if any(alias in text for alias in aliases)]


class KnowledgeSearch:
    def __init__(self, connect):
        self.connect = connect

    async def search_knowledge(self, query, group_ids=None, service=None, limit=5):
        values = {**search_terms(query), "limit": bounded_limit(limit), "groups": group_ids or []}
        if service:
            explicit = service.strip().lower()
            scopes = [SHORT_NAMES[explicit]] if explicit in SHORT_NAMES else identify_scopes(explicit)
            if len(scopes) != 1:
                return {"passages": [], "warnings": ["service_scope_unknown"]}
        else:
            scopes = identify_scopes(query)

        async with self.connect() as connection, connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute("""
                WITH terms AS (
                    SELECT plainto_tsquery('russian', %(all_terms)s) AS all_terms,
                           to_tsquery('russian', %(any_term)s) AS any_term
                ), matches AS (
                    SELECT source_id, service, group_ids, payload,
                           CASE WHEN document @@ all_terms THEN 2 ELSE 0 END
                           + ts_rank_cd(document, any_term, 32) AS rank
                    FROM support_data.knowledge CROSS JOIN terms
                    WHERE document @@ any_term
                      AND (cardinality(%(services)s::text[]) = 0 OR service = ANY(%(services)s::text[]))
                      AND (cardinality(group_ids) = 0 OR group_ids && %(groups)s::text[])
                )
                SELECT payload, cardinality(group_ids) = 0
                FROM matches ORDER BY rank DESC, source_id LIMIT %(limit)s
                """, {**values, "services": scopes})
            rows = await cursor.fetchall()

        warnings = []
        if len(scopes) != 1:
            warnings.append("service_scope_not_confirmed")
        if group_ids and any(general for _, general in rows):
            warnings.append("scope_limit: passages are service-level, product applicability is unconfirmed")
        return {"passages": [payload for payload, _ in rows], "warnings": warnings}
