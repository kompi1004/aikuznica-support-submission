"""Adapter for an injected official AsyncOpenAI client (Chat Completions tools).

No credentials or model defaults here. The server owner configures the client,
provider URL, timeouts, max_retries and selected model. Other providers implement
the same complete(messages, tools) method; wire compatibility must be checked.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass
class ModelReply:
    calls: list[ToolCall]
    content: str | None = None
    usage: dict = field(default_factory=dict)
    model: str | None = None
    finish_reason: str | None = None


class ChatModel(Protocol):
    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelReply: ...


class OpenAIChatModel:
    def __init__(self, client: Any, model: str, max_completion_tokens: int = 2500):
        if not model or max_completion_tokens < 1:
            raise ValueError("model_and_positive_token_limit_required")
        self.client = client
        self.model = model
        self.max_completion_tokens = max_completion_tokens

    async def complete(self, messages, tools):
        options = {}
        if self.model == "@cf/google/gemma-4-26b-a4b-it":
            options["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        response = await self.client.chat.completions.create(
            model=self.model, messages=messages, tools=tools,
            tool_choice="required", parallel_tool_calls=False,
            max_completion_tokens=self.max_completion_tokens, **options,
        )
        choice = response.choices[0]
        message = choice.message
        usage = response.usage
        cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None)
        return ModelReply(
            calls=[ToolCall(call.id, call.function.name, call.function.arguments)
                   for call in (message.tool_calls or [])],
            content=message.content,
            usage={"input_tokens": getattr(usage, "prompt_tokens", None),
                   "output_tokens": getattr(usage, "completion_tokens", None),
                   "cached_input_tokens": cached},
            model=response.model,
            finish_reason=getattr(choice, "finish_reason", None),
        )
