"""Optional real-SDK wire test with an in-process transport; never calls an LLM."""

import importlib.util
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from apps.api.app.agent import ConsultationEngine, OpenAIChatModel, SearchTools


SDK_AVAILABLE = (importlib.util.find_spec("openai") is not None and
                 importlib.util.find_spec("httpx2") is not None)


@unittest.skipUnless(SDK_AVAILABLE, "Optional check requires openai 3.60.0 (includes httpx2)")
class SDKWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_serializes_and_parses_a_tool_round_trip_without_network(self):
        from openai import AsyncOpenAI
        import httpx2

        seen = []

        def handle(request):
            body = json.loads(request.content)
            seen.append(body)
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(body["tool_choice"], "required")
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
            self.assertEqual(len(body["tools"]), 4)
            if len(seen) == 1:
                name, args = "search_knowledge", {
                    "query": "Где ключи", "group_ids": None, "service": "lk", "limit": 3}
            else:
                self.assertEqual(body["messages"][-1]["role"], "tool")
                tool_result = json.loads(body["messages"][-1]["content"])
                self.assertEqual(tool_result["data"]["passages"][0]["source_id"], "wire-kb")
                name, args = "finish_consultation", {
                    "text": "Откройте раздел выдачи ключей.", "status": "answer", "offer_ids": [],
                    "source_ids": ["wire-kb"], "requirement_updates": [], "manager_reason": None}
            return httpx2.Response(200, json={
                "id": f"test-{len(seen)}", "object": "chat.completion", "created": 1,
                "model": "test-wire-model", "choices": [{"index": 0, "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "content": None, "tool_calls": [{
                        "id": f"call-{len(seen)}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}})

        transport = httpx2.MockTransport(handle)
        async with AsyncOpenAI(api_key="test-not-a-real-key", base_url="https://test.invalid/v1",
                              max_retries=0, http_client=httpx2.AsyncClient(transport=transport)) as client:
            tools = SearchTools(AsyncMock(), AsyncMock(), AsyncMock(return_value={
                "passages": [{"source_id": "wire-kb", "url": "https://example.org/help", "service": "lk",
                              "title": "Тест", "text": "Тестовый текст", "retrieved_at": "test"}], "warnings": []}))
            engine = ConsultationEngine(OpenAIChatModel(client, "@cf/google/gemma-4-26b-a4b-it"), tools)
            result = await engine.run("Где ключи?")
        self.assertEqual(result.response["status"], "answer")
        self.assertEqual(result.usage[0]["input_tokens"], 11)
        self.assertEqual(len(seen), 2)
        tools.search_knowledge.assert_awaited_once_with(query="Где ключи", group_ids=None, service="lk", limit=3)
