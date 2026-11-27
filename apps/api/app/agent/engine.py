"""A bounded model/tool loop, independent from HTTP and database transactions."""

import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import json
import re
from time import perf_counter

from ..catalog.licensing import customer_conditions, explicit_offer_id
from .evidence import Evidence, requested_protection
from .prompt import SYSTEM_PROMPT
from .provider import ChatModel
from .schemas import SCHEMAS, ToolInputError, tool_definitions, validate
from .tools import SearchTools


PENDING_SEARCH = re.compile(r"\b(?:ищу|проверяю|изучаю|проверю|поищу|подберу)\b", re.IGNORECASE)


@dataclass
class TurnResult:
    response: dict
    trace: list[dict]
    usage: list[dict]
    latency_ms: int


class AgentError(Exception):
    """Safe error code plus internal measurements, not a fabricated LLM answer."""

    def __init__(self, code, trace=None, usage=None):
        super().__init__(code)
        self.code = code
        self.trace = trace or []
        self.usage = usage or []


def _has_repeated_sentences(text):
    sentences = re.split(r"(?<=[.!?…])\s+|\n+", text.casefold())
    counts = Counter()
    for sentence in sentences:
        words = re.findall(r"[^\W_]+", sentence)
        if len(words) >= 5:
            phrase = " ".join(words)
            counts[phrase] += 1
            if counts[phrase] >= 3:
                return True
    return False


def _fallback_after_invalid_output(requirements, trace, reason):
    trace.append({"kind": "rule", "name": "invalid_model_output_fallback", "reason": reason})
    return {
        "text": "Не удалось сформировать ответ. Можно повторить запрос или передать оператору контекст диалога.",
        "status": "manager_required",
        "offers": [],
        "sources": [],
        "requirements": requirements,
        "manager_reason": "Помочь клиенту с вопросом из диалога.",
    }


def _reject_constant(value):
    raise ToolInputError("non_json_constant")


def _matching_final_calls(calls):
    if len(calls) == 1:
        return True
    if any(call.name != "finish_consultation" for call in calls):
        return False
    try:
        canonical = {json.dumps(json.loads(call.arguments, parse_constant=_reject_constant), sort_keys=True)
                     for call in calls}
    except (ValueError, RecursionError):
        return False
    return len(canonical) == 1


def _procedural_query(users):
    latest = users[-1].casefold().replace("ё", "е")
    if any(text in latest for text in ("не помог", "уже пробовал", "дайте оператора", "переведите на оператора")):
        return None
    if (re.search(r"\b(?:где|как)\s+(?:скачать|найти|посмотреть|получить)\b", latest)
            and re.search(r"\bключ(?:и|а|ей|у)?\b", latest) and "lk.softline.ru" in latest):
        return "скачать ключи дистрибутивы", "lk", "keys"
    context = " ".join(users[-2:]).casefold().replace("ё", "е")
    if "google workspace" in latest and ("счет" in context or "оплат" in latest):
        return "google workspace счет", "lk", "workspace"
    return None


def _needs_invoice_service(users):
    latest = users[-1].casefold().replace("ё", "е")
    mentions_service = re.search(r"\bgoogle workspace\b|\bsoftline подписки\b|\b(?:lk|store|subs|googleapps)\.softline\.ru\b",
                                 " ".join(users[-2:]).casefold())
    return (not mentions_service and "следующ" in latest and "месяц" in latest
            and re.search(r"\b(?:как|где)\s+(?:выставить|сформировать|получить|найти)\s+счет\b", latest))


class ConsultationEngine:
    def __init__(self, model: ChatModel, tools: SearchTools, *, max_rounds=8,
                 timeout_seconds=60, tool_timeout_seconds=10, max_tool_chars=60000,
                 max_context_chars=60000):
        if min(max_rounds, timeout_seconds, tool_timeout_seconds, max_tool_chars, max_context_chars) <= 0:
            raise ValueError("positive_limits_required")
        self.model, self.tools = model, tools
        self.max_rounds = max_rounds
        self.timeout_seconds = timeout_seconds
        self.tool_timeout_seconds = tool_timeout_seconds
        self.max_tool_chars = max_tool_chars
        self.max_context_chars = max_context_chars

    async def run(self, message: str, *, history=None, requirements=None) -> TurnResult:
        if not isinstance(message, str) or not message.strip() or len(message) > 12000:
            raise AgentError("invalid_message")
        history, requirements = deepcopy(history or []), deepcopy(requirements or {})
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        # Never replay system/tool roles or the model's raw protocol from public history.
        users = []
        for entry in history:
            if entry.get("role") not in {"user", "assistant"} or not isinstance(entry.get("text"), str):
                raise AgentError("invalid_history")
            content = entry["text"]
            if entry["role"] == "assistant":
                # Keep card identity for follow-ups such as "the second option".
                # Historical prices are deliberately not replayed as current facts.
                content = json.dumps({"text": content, "previous_offers": [
                    {key: offer.get(key) for key in ("offer_id", "group_id", "name")}
                    for offer in entry.get("offers", [])
                ]}, ensure_ascii=False)
            messages.append({"role": entry["role"], "content": content})
            if entry["role"] == "user":
                users.append(entry["text"])
        messages.append({"role": "user", "content": json.dumps(
            {"saved_requirements": requirements, "message": message}, ensure_ascii=False)})
        users.append(message)
        if len(json.dumps(messages, ensure_ascii=False)) > self.max_context_chars:
            raise AgentError("context_limit")
        if _needs_invoice_service(users):
            return TurnResult({"text": "Для какого сервиса или подписки вам нужен счёт на следующий месяц?",
                               "status": "clarify", "offers": [], "sources": [], "requirements": requirements,
                               "manager_reason": None}, [{"kind": "rule", "name": "clarify_invoice_service"}], [], 0)
        trace, usage = [], []
        started = perf_counter()
        try:
            response = await asyncio.wait_for(self._loop(messages, requirements, users, trace, usage),
                                              timeout=self.timeout_seconds)
        except asyncio.TimeoutError:
            raise AgentError("turn_timeout", trace, usage) from None
        return TurnResult(response, trace, usage, round((perf_counter() - started) * 1000))

    async def _read_evidence(self, name, args, license_conditions, evidence):
        raw = await asyncio.wait_for(self.tools.execute(name, args, license_conditions=license_conditions),
                                     timeout=self.tool_timeout_seconds)
        if len(json.dumps(raw, ensure_ascii=False)) > self.max_tool_chars:
            raise ToolInputError("tool_result_too_large_narrow_query")
        return evidence.ingest(name, raw)

    @staticmethod
    def _result_ids(result):
        ids = {}
        for collection, identifier in (("products", "group_id"), ("offers", "offer_id"),
                                       ("passages", "source_id"), ("sources", "source_id")):
            rows = result.get(collection)
            if isinstance(rows, list):
                ids[collection] = [row[identifier] for row in rows
                                   if isinstance(row, dict) and isinstance(row.get(identifier), str)][:20]
        return ids

    async def _prefetch_offer(self, messages, latest_message, evidence, trace):
        offer_id = explicit_offer_id(latest_message)
        if offer_id is None:
            return
        args = {"group_id": None, "offer_id": offer_id, "limit": 1}
        started = perf_counter()
        try:
            result = await self._read_evidence("get_product_options", args, evidence.license_conditions, evidence)
        except Exception:
            trace.append({"kind": "tool", "name": "get_product_options", "status": "tool_unavailable",
                          "trigger": "explicit_offer_id"})
            return
        if result["offers"]:
            current = json.loads(messages[-1]["content"])
            current["exact_offer_from_catalog"] = result
            messages[-1]["content"] = json.dumps(current, ensure_ascii=False)
        trace.append({"kind": "tool", "name": "get_product_options", "status": "ok",
                      "result_ids": self._result_ids(result),
                      "trigger": "explicit_offer_id", "latency_ms": round((perf_counter() - started) * 1000)})

    async def _prefetch_guidance(self, messages, users, evidence, trace):
        request = _procedural_query(users)
        if not request:
            return
        query, service, kind = request
        args = {"query": query, "group_ids": None, "service": service, "limit": 6}
        entry = {"kind": "tool", "name": "search_knowledge", "trigger": "procedure", "arguments": json.dumps(args, ensure_ascii=False)}
        try:
            result = await self._read_evidence("search_knowledge", args, {}, evidence)
        except Exception:
            trace.append({**entry, "status": "tool_unavailable"})
            return
        trace.append({**entry, "status": "ok", "result_ids": self._result_ids(result)})
        passages = [p for p in result["passages"] if (p.get("url") or "").split("#", 1)[0] ==
                    ("https://docs.softline.com/ru-ru/lk/fulfillment" if kind == "keys" else
                     "https://docs.softline.com/ru-ru/lk/invoices")]
        if kind == "workspace":
            passages = [p for p in passages if "google workspace" in p["text"].casefold()]
        if not passages:
            return
        evidence.guidance_source_ids.update(p["source_id"] for p in passages)
        current = json.loads(messages[-1]["content"])
        current["procedural_guidance"] = passages
        messages[-1]["content"] = json.dumps(current, ensure_ascii=False)

    async def _attach_product_options(self, result, evidence, trace):
        products = result["products"]
        if len(products) != 1 or not isinstance(products[0], dict):
            return
        product = products[0]
        offer_id = product.get("offer_id")
        group_id = product.get("group_id") if not offer_id and evidence.license_conditions else None
        if not (offer_id or group_id):
            return
        started = perf_counter()
        try:
            result["catalog_options"] = await self._read_evidence(
                "get_product_options", {"offer_id": offer_id, "group_id": group_id, "limit": 1 if offer_id else 3},
                evidence.license_conditions, evidence)
        except Exception:
            trace.append({"kind": "tool", "name": "get_product_options", "status": "tool_unavailable",
                          "trigger": "single_search_result"})
            return
        trace.append({"kind": "tool", "name": "get_product_options", "status": "ok",
                      "result_ids": self._result_ids(result["catalog_options"]),
                      "trigger": "single_search_result", "latency_ms": round((perf_counter() - started) * 1000)})

    async def _loop(self, messages, requirements, users, trace, usage):
        license_conditions = customer_conditions(users)
        evidence = Evidence(license_conditions=license_conditions, required_capabilities=requested_protection(users))
        cache = {}
        failed_reads = {}
        await self._prefetch_offer(messages, users[-1], evidence, trace)
        await self._prefetch_guidance(messages, users, evidence, trace)
        definitions = tool_definitions()
        finish_only = False
        for round_number in range(1, self.max_rounds + 1):
            if len(json.dumps(messages, ensure_ascii=False)) > self.max_context_chars:
                raise AgentError("context_limit", trace, usage)
            started = perf_counter()
            finalize = finish_only or round_number == self.max_rounds
            allowed = [tool for tool in definitions
                       if not finalize or tool["function"]["name"] == "finish_consultation"]
            try:
                reply = await self.model.complete(deepcopy(messages), deepcopy(allowed))
            except Exception:
                trace.append({"kind": "model", "round": round_number, "status": "unavailable"})
                raise AgentError("model_unavailable", trace, usage) from None
            usage.append({"model": reply.model, **reply.usage})
            model_entry = {"kind": "model", "round": round_number, "status": "ok",
                           "latency_ms": round((perf_counter() - started) * 1000)}
            if reply.finish_reason is not None:
                model_entry["finish_reason"] = reply.finish_reason
            trace.append(model_entry)
            if reply.finish_reason == "length":
                return _fallback_after_invalid_output(requirements, trace, "model_token_limit")
            if not 1 <= len(reply.calls) <= 4:
                raise AgentError("invalid_model_protocol", trace, usage)
            batch_ids = set()
            for call in reply.calls:
                if (not isinstance(call.call_id, str) or not call.call_id or
                        call.call_id in batch_ids or
                        not isinstance(call.arguments, str) or len(call.arguments) > 20000):
                    raise AgentError("invalid_model_protocol", trace, usage)
                batch_ids.add(call.call_id)
            messages.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": call.call_id, "type": "function", "function": {
                    "name": call.name, "arguments": call.arguments}}
                for call in reply.calls
            ]})
            # Some providers return a batch despite parallel_tool_calls=False.
            # Execute validated reads in order and return one result per call ID.
            identical_finalization = _matching_final_calls(reply.calls)
            only_cached_reads = True
            for call in reply.calls:
                started = perf_counter()
                cached = False
                key = None
                try:
                    if call.name == "finish_consultation" and not identical_finalization:
                        raise ToolInputError("finish_consultation_must_be_called_alone")
                    if finalize and call.name != "finish_consultation":
                        raise ToolInputError("finish_with_current_evidence")
                    if call.name not in SCHEMAS:
                        raise ToolInputError("unknown_tool")
                    args = json.loads(call.arguments, parse_constant=_reject_constant)
                    validate(args, SCHEMAS[call.name])
                    if call.name == "finish_consultation":
                        if _has_repeated_sentences(args["text"]):
                            return _fallback_after_invalid_output(requirements, trace, "repeated_answer_text")
                        if args["status"] == "clarify" and PENDING_SEARCH.search(args["text"]):
                            if not finalize:
                                raise ToolInputError("search_progress_is_not_a_result")
                            args = {**args, "status": "manager_required", "offer_ids": [], "source_ids": [],
                                    "text": "По имеющимся данным не удалось подтвердить подходящий вариант. "
                                            "Можно передать оператору требования из этого диалога.",
                                    "manager_reason": "Проверить подходящие лицензии по требованиям клиента."}
                        response = evidence.finish(args, requirements, users)
                        trace.append({"kind": "tool", "name": call.name, "status": "ok",
                                      "result_ids": self._result_ids(response)})
                        return response
                    key = call.name + json.dumps(args, sort_keys=True, ensure_ascii=False)
                    if key in cache:
                        result = cache[key]
                        cached = True
                        output = {"ok": True, "data": result}
                    elif key in failed_reads:
                        output = failed_reads[key]
                        cached = True
                    else:
                        result = await self._read_evidence(call.name, args, license_conditions, evidence)
                        if call.name == "search_products":
                            await self._attach_product_options(result, evidence, trace)
                        cache[key] = result
                        output = {"ok": True, "data": result}
                except ToolInputError as exc:
                    output = {"ok": False, "error": "invalid_arguments_or_evidence", "detail": str(exc)}
                    if str(exc) == "put_prices_and_links_in_cards_and_sources":
                        output["hint"] = ("Повтори finish_consultation без сумм и URL в поле text. "
                                          "Сохрани нужные offer_ids и source_ids: интерфейс сам покажет цены и ссылки.")
                    if str(exc) == "offer_license_conditions_not_confirmed":
                        output["hint"] = ("Сверь license_issues. Предложи только подтверждённый вариант. "
                                          "Если подходящих данных нет, объясни расхождение или уточни условие.")
                    if str(exc) == "offer_capabilities_not_confirmed":
                        output["hint"] = ("Для рекомендованной редакции нужны источники по всем обязательным функциям. "
                                          "Если их нет, уточни недостающее или покажи вариант с ограничением в clarify.")
                    if str(exc) == "cite_procedural_guidance":
                        output["hint"] = "Дай полезную инструкцию и укажи source_id из procedural_guidance."
                    if str(exc) == "search_progress_is_not_a_result":
                        output["hint"] = ("Проверь варианты в текущей реплике. В фоне поиск не выполняется. "
                                          "Дай результат, задай конкретное уточнение или предложи оператора.")
                except (ValueError, TypeError, KeyError, AttributeError):
                    # Fixed code only; never feed exceptions from a database/provider to the model.
                    output = {"ok": False, "error": "invalid_arguments_or_evidence",
                              "hint": "Проверь формат, ID и источники; сузь запрос. Для требований нужна точная цитата клиента."}
                except Exception:
                    output = {"ok": False, "error": "tool_unavailable",
                              "hint": "Этот запрос уже не сработал. Попробуй короткое название категории "
                                      "или продукта, либо обозначь нехватку данных и предложи оператора."}
                    if key is not None:
                        failed_reads[key] = output
                entry = {"kind": "tool", "name": call.name, "arguments": call.arguments,
                         "status": "ok" if output["ok"] else output["error"], "cached": cached,
                         "latency_ms": round((perf_counter() - started) * 1000)}
                if output["ok"]:
                    entry["result_ids"] = self._result_ids(result)
                elif "detail" in output:
                    entry["error_detail"] = output["detail"]
                trace.append(entry)
                messages.append({"role": "tool", "tool_call_id": call.call_id,
                                 "content": json.dumps(output, ensure_ascii=False)})
                only_cached_reads = only_cached_reads and cached
            finish_only = finish_only or only_cached_reads
        raise AgentError("step_limit", trace, usage)
