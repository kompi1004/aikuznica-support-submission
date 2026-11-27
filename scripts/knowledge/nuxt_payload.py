"""Read a Nuxt data literal through an AST; never evaluate page JavaScript."""

from __future__ import annotations

import math


def _literal(node: dict, names: dict, depth: int = 0):
    if depth > 120:
        raise ValueError("nuxt_data_too_deep")
    kind = node.get("type")
    if kind == "Literal" and "regex" not in node:
        value = node.get("value")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("nuxt_non_finite_number")
        return value
    if kind == "Identifier":
        name = node["name"]
        if name == "undefined":
            return None
        if name not in names:
            raise ValueError("nuxt_unknown_identifier")
        return names[name]
    if kind == "ArrayExpression":
        return [_literal(item, names, depth + 1) if item else None for item in node["elements"]]
    if kind == "ObjectExpression":
        result = {}
        for prop in node["properties"]:
            if prop.get("type") != "Property" or prop.get("computed") or prop.get("method") or prop.get("kind") != "init":
                raise ValueError("nuxt_non_literal_property")
            key = prop["key"]
            if key["type"] not in {"Identifier", "Literal"}:
                raise ValueError("nuxt_invalid_property_name")
            name = key["name"] if key["type"] == "Identifier" else str(key["value"])
            if name in {"__proto__", "constructor", "prototype"}:
                raise ValueError("nuxt_unsafe_property_name")
            result[name] = _literal(prop["value"], names, depth + 1)
        return result
    if kind == "UnaryExpression":
        value = _literal(node["argument"], names, depth + 1)
        operator = node["operator"]
        if operator == "void" and value == 0:
            return None
        if operator == "!" and isinstance(value, (bool, int, float)):
            return not value
        if operator in {"-", "+"} and type(value) in {int, float}:
            return -value if operator == "-" else value
    if kind == "CallExpression":
        callee = node.get("callee", {})
        if (callee.get("type") == "MemberExpression" and not callee.get("computed")
                and callee.get("object") == {"type": "Identifier", "name": "Object"}
                and callee.get("property") == {"type": "Identifier", "name": "create"}
                and len(node["arguments"]) == 2):
            prototype = _literal(node["arguments"][0], names, depth + 1)
            descriptors = _literal(node["arguments"][1], names, depth + 1)
            if prototype is not None or not isinstance(descriptors, dict):
                raise ValueError("nuxt_invalid_data_descriptors")
            if any(not isinstance(item, dict) or "value" not in item or set(item) - {"value", "writable", "enumerable", "configurable"}
                   for item in descriptors.values()):
                raise ValueError("nuxt_non_value_descriptor")
            return {key: item["value"] for key, item in descriptors.items()}
    raise ValueError("nuxt_executable_or_unsupported_expression:" + str(kind))


def read_nuxt_data(source: str) -> dict:
    import esprima

    try:
        program = esprima.parseScript(source).toDict()
    except esprima.Error as error:
        raise ValueError("nuxt_invalid_data_syntax") from error
    statements = program.get("body", [])
    if len(statements) != 1 or statements[0]["type"] != "ExpressionStatement":
        raise ValueError("nuxt_expected_single_assignment")
    assignment = statements[0]["expression"]
    if assignment.get("type") != "AssignmentExpression" or assignment.get("operator") != "=":
        raise ValueError("nuxt_expected_assignment")
    target = assignment["left"]
    if (target.get("type") != "MemberExpression" or target.get("computed")
            or target["object"] != {"type": "Identifier", "name": "window"}
            or target["property"] != {"type": "Identifier", "name": "__NUXT__"}):
        raise ValueError("nuxt_expected_data_target")
    expression = assignment["right"]
    if expression.get("type") == "ObjectExpression":
        result = _literal(expression, {})
    else:
        if expression.get("type") != "CallExpression" or expression["callee"].get("type") != "FunctionExpression":
            raise ValueError("nuxt_expected_literal_data_wrapper")
        function = expression["callee"]
        body = function["body"]["body"]
        parameters = function["params"]
        if len(body) != 1 or body[0]["type"] != "ReturnStatement" or any(param["type"] != "Identifier" for param in parameters):
            raise ValueError("nuxt_wrapper_contains_code")
        if len(parameters) != len(expression["arguments"]):
            raise ValueError("nuxt_parameter_count_mismatch")
        names = {param["name"]: _literal(value, {}) for param, value in zip(parameters, expression["arguments"])}
        result = _literal(body[0]["argument"], names)
    if not isinstance(result, dict):
        raise ValueError("nuxt_expected_data_object")
    return result
