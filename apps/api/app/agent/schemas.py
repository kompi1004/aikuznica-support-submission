"""Small, closed tool contracts. No arbitrary Python, SQL or URL-fetching tool."""


class ToolInputError(ValueError):
    """A fixed application-owned validation code, safe to return to the model."""


def obj(properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def string(maximum=2000, nullable=False):
    return {"type": ["string", "null"] if nullable else "string",
            "minLength": 1, "maxLength": maximum}


def array(items, maximum=10):
    return {"type": "array", "items": items, "maxItems": maximum}


LIMIT = {"type": "integer", "minimum": 1, "maximum": 10}
SCHEMAS = {
    "search_products": obj({"query": string(), "limit": LIMIT}),
    "get_product_options": obj({"group_id": string(300, True),
                                "offer_id": string(300, True), "limit": LIMIT}),
    "search_knowledge": obj({"query": string(),
                             "group_ids": {"type": ["array", "null"],
                                           "items": string(300), "maxItems": 10},
                             "service": string(100, True), "limit": LIMIT}),
    "finish_consultation": obj({
        "text": string(6000),
        "status": {"type": "string", "enum": ["clarify", "answer", "recommendation", "manager_required"]},
        "offer_ids": array(string(300), 3),
        "source_ids": array(string(500), 15),
        "requirement_updates": array(obj({"field": string(100), "value": string(1000, True),
                                          "evidence_quote": string(1000)}), 20),
        "manager_reason": string(1500, True),
    }),
}

DESCRIPTIONS = {
    "search_products": "Найти группы продуктов по названию, артикулу или потребности. Не выбирает конкретную лицензию.",
    "get_product_options": "Получить варианты покупки по группе ИЛИ offer_id. Вызывать перед показом любой карточки в текущей реплике.",
    "search_knowledge": "Найти подтверждающие фрагменты. Учитывать сервис: правила подписок не всегда применимы к Store.",
    "finish_consultation": "Завершить реплику. Только ID из инструментов. Требования — с точной цитатой клиента; null отменяет условие. Цены и ссылки показываются карточками/источниками, не в text.",
}


def tool_definitions():
    return [{"type": "function", "function": {"name": name, "description": DESCRIPTIONS[name],
                                               "strict": True, "parameters": schema}}
            for name, schema in SCHEMAS.items()]


def validate(value, schema):
    """Validate the JSON-schema subset used above, including non-strict providers."""
    types = schema["type"]
    types = types if isinstance(types, list) else [types]
    kind = ("null" if value is None else "boolean" if isinstance(value, bool) else
            "string" if isinstance(value, str) else "integer" if isinstance(value, int) else
            "object" if isinstance(value, dict) else "array" if isinstance(value, list) else "unsupported")
    if kind not in types:
        raise ToolInputError("invalid_argument_type")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolInputError("invalid_argument_enum")
    if kind == "object":
        if set(value) != set(schema["properties"]):
            raise ToolInputError("invalid_argument_fields")
        for key, item in value.items():
            validate(item, schema["properties"][key])
    elif kind == "array":
        if len(value) > schema["maxItems"]:
            raise ToolInputError("too_many_items")
        for item in value:
            validate(item, schema["items"])
    elif kind == "string":
        if not value.strip() or not schema.get("minLength", 1) <= len(value) <= schema.get("maxLength", 6000):
            raise ToolInputError("invalid_argument_length")
    elif kind == "integer":
        if not schema["minimum"] <= value <= schema["maximum"]:
            raise ToolInputError("invalid_argument_range")
