"""Public chat routes. The composition root supplies the engine and persistent storage."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StringConstraints

from ..agent import AgentError, ConsultationEngine, TurnResult


logger = logging.getLogger(__name__)
Identifier = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=128)]
MessageText = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=12000, pattern=r"\S")]
Status = Literal["clarify", "answer", "recommendation", "manager_required"]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: Identifier | None = None
    message: MessageText
    request_id: Identifier


class ChatResponse(BaseModel):
    conversation_id: str
    message_id: str
    text: str
    status: Status
    offers: list[dict]
    sources: list[dict]
    requirements: dict
    manager_reason: str | None


class ChatError(BaseModel):
    code: str
    message: str
    request_id: str | None


@dataclass(frozen=True)
class StoredTurn:
    conversation_id: str
    message_id: str
    response: dict


RunTurn = Callable[[list[dict], dict], Awaitable[TurnResult]]


class ConversationNotFound(Exception):
    """A supplied conversation ID does not exist."""


class RequestConflict(Exception):
    """This request ID is already bound to a different input."""


class TurnInProgress(Exception):
    """This turn or another turn in the same conversation is still running."""


class ChatStorage(Protocol):
    async def execute_turn(
        self, *, conversation_id: str | None, request_id: str, message: str, run: RunTurn
    ) -> StoredTurn:
        """Run on stored state and atomically save one turn, or return the original saved reply.

        Reserve request_id before calling run. Match repeats on both original conversation_id
        (including None) and exact message. Serialize turns within a conversation, or raise
        TurnInProgress. If run fails/cancels, release the reservation and save no partial turn.
        Do not keep a database transaction open while waiting for the model.
        """
        ...


def error_response(status_code: int, code: str, message: str, request_id: str | None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"code": code, "message": message, "request_id": request_id}
    )


class ChatRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def handle_validation(request: Request):
            try:
                return await handle(request)
            except RequestValidationError as exc:
                body = exc.body if isinstance(exc.body, dict) else {}
                request_id = body.get("request_id")
                if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
                    request_id = None
                return error_response(422, "invalid_request", "Проверьте сообщение и параметры чата.", request_id)

        return handle_validation


AGENT_ERRORS = {
    "invalid_message": (422, "Введите непустое сообщение длиной до 12 000 символов."),
    "context_limit": (422, "Диалог стал слишком длинным. Начните новый диалог."),
    "turn_timeout": (504, "Ответ занял слишком много времени. Повторите запрос."),
    "model_unavailable": (503, "Помощник временно недоступен. Повторите запрос позже."),
    "invalid_model_protocol": (502, "Помощник не смог подготовить ответ. Повторите запрос."),
    "step_limit": (502, "Помощник не завершил подбор. Уточните вопрос и отправьте его снова."),
}


def create_chat_router(*, engine: ConsultationEngine, storage: ChatStorage) -> APIRouter:
    router = APIRouter(prefix="/api/v1", route_class=ChatRoute)

    @router.post("/chat", response_model=ChatResponse,
                 responses={code: {"model": ChatError} for code in (404, 409, 422, 500, 502, 503, 504)})
    async def chat(payload: ChatRequest):
        async def run(history: list[dict], requirements: dict) -> TurnResult:
            return await engine.run(payload.message, history=history, requirements=requirements)

        try:
            saved = await storage.execute_turn(
                conversation_id=payload.conversation_id, request_id=payload.request_id,
                message=payload.message, run=run,
            )
            return ChatResponse.model_validate({
                **saved.response, "conversation_id": saved.conversation_id, "message_id": saved.message_id,
            })
        except ConversationNotFound:
            return error_response(404, "conversation_not_found", "Диалог не найден.", payload.request_id)
        except RequestConflict:
            return error_response(409, "request_conflict", "Этот номер запроса уже использован.", payload.request_id)
        except TurnInProgress:
            return error_response(409, "turn_in_progress", "Дождитесь ответа и повторите запрос.", payload.request_id)
        except AgentError as exc:
            status_code, message = AGENT_ERRORS.get(exc.code, (500, "Не удалось обработать сообщение."))
            logger.warning("Chat agent error code=%s request_id=%r", exc.code, payload.request_id)
            return error_response(status_code, exc.code, message, payload.request_id)
        except Exception as exc:
            logger.error("Chat server error type=%s request_id=%r", type(exc).__name__, payload.request_id)
            return error_response(500, "internal_error", "Не удалось обработать сообщение.", payload.request_id)

    return router
