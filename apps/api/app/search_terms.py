"""Input shared by the PostgreSQL full-text searches."""

import re


LOW_SIGNAL = {"нужен", "нужна", "нужно", "нужны", "хочу", "ищу", "подскажите", "пожалуйста"}


def search_terms(query, generic=()):
    words = re.findall(r"[^\W_]+", query.casefold())
    terms = list(dict.fromkeys(word for word in words if len(word) > 1 and word not in LOW_SIGNAL))[:24]
    specific = [word for word in terms if word not in generic]
    if len(specific) >= 2:
        terms = specific
    return {"exact": query.strip().lower(), "all_terms": " ".join(terms), "any_term": " | ".join(terms)}


def bounded_limit(limit):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Search limit must be between 1 and 50")
    return limit
