"""Public chat routes. The composition root supplies the engine and persistent storage."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from hmac import compare_digest
import logging
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
    role: Literal["assistant", "user"] = "assistant"
    mode: Literal["bot", "operator"] = "bot"


class ChatError(BaseModel):
    code: str
    message: str
    request_id: str | None


class HistoryMessage(BaseModel):
    message_id: Identifier
    role: Literal["user", "assistant", "operator"]
    text: str
    offers: list[dict] = Field(default_factory=list)
    sources: list[dict] = Field(default_factory=list)
    created_at: datetime
    status: Status | None = None
    manager_reason: str | None = None


class ConversationHistory(BaseModel):
    conversation_id: Identifier
    messages: list[HistoryMessage]
    requirements: dict
    mode: Literal["bot", "operator"] = "bot"


class ConversationSummary(BaseModel):
    conversation_id: Identifier
    mode: Literal["bot", "operator"]
    title: str
    preview: str
    created_at: datetime
    updated_at: datetime


class ConversationList(BaseModel):
    conversations: list[ConversationSummary]


class OperatorReplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: MessageText
    request_id: Identifier


class SavedOperatorReply(BaseModel):
    conversation_id: Identifier
    delivery: Literal["saved"] = "saved"
    message: HistoryMessage


class ManagerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: Identifier | None
    request_id: Identifier
    reason: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=2000)]
    offer_ids: list[Identifier] = Field(max_length=20)


class SavedManagerRequest(BaseModel):
    manager_request_id: Identifier
    conversation_id: Identifier
    status: Literal["saved"] = "saved"
    mode: Literal["operator"] = "operator"


class ManagerRequestSummary(BaseModel):
    manager_request_id: Identifier
    conversation_id: Identifier
    reason: str
    status: Literal["saved"]
    created_at: datetime


class ManagerRequestDetail(ManagerRequestSummary):
    snapshot: dict


class ManagerRequestList(BaseModel):
    requests: list[ManagerRequestSummary]


class HealthResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    catalog_ready: bool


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


class UnknownConversationOffer(Exception):
    """A selected offer is absent from the stored conversation."""


class ManagerRequestNotFound(Exception):
    """The requested operator queue record does not exist."""


class OperatorNotRequested(Exception):
    """An operator may reply only after an explicit handoff."""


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

    async def read_conversation(self, conversation_id: str) -> ConversationHistory:
        """Return the committed dialog snapshot in chronological order or raise ConversationNotFound."""
        ...

    async def save_manager_request(
        self, *, request: ManagerRequest, build_snapshot: Callable[[ConversationHistory], dict]
    ) -> str:
        """Persist the callback's snapshot and return the ID of the local queue record.

        Check request_id on the manager route before building the snapshot. An identical
        retry returns the saved ID even if the conversation has changed. A changed input
        raises RequestConflict. Read the committed history and insert the queue record
        atomically. For null conversation_id, create the empty conversation in the same
        transaction. ConversationNotFound and snapshot validation failures save nothing.
        """
        ...

    async def read_manager_request(self, manager_request_id: str) -> dict:
        """Return saved metadata and the original snapshot, or raise ManagerRequestNotFound."""
        ...

    async def list_manager_requests(self, limit: int = 100) -> list[dict]:
        """Return recent metadata only, most recent first."""
        ...

    async def list_conversations(self, *, mode: str = "bot", limit: int = 100) -> list[dict]:
        ...

    async def save_operator_reply(self, *, conversation_id: str, request: OperatorReplyRequest) -> dict:
        """Append a durable operator message, or replay the original request_id."""
        ...


def manager_snapshot(history: ConversationHistory, request: ManagerRequest) -> dict:
    offers = {
        offer["offer_id"]: offer
        for message in history.messages
        if message.role == "assistant"
        for offer in message.offers
        if isinstance(offer.get("offer_id"), str)
    }
    ids = list(dict.fromkeys(request.offer_ids))
    if any(offer_id not in offers for offer_id in ids):
        raise UnknownConversationOffer
    customer_question = next((m.text for m in reversed(history.messages) if m.role == "user"), None)
    latest_reply = next((m for m in reversed(history.messages) if m.role == "assistant"), None)
    operator_question = latest_reply.manager_reason if latest_reply and latest_reply.status == "manager_required" else None
    return {
        **history.model_dump(mode="json"),
        "reason": request.reason,
        "offers": [offers[offer_id] for offer_id in ids],
        "operator_brief": {
            "known_requirements": {key: item["value"] for key, item in history.requirements.items()
                                   if isinstance(item, dict) and isinstance(item.get("value"), str)},
            "customer_question": customer_question,
            "question_for_operator": operator_question or request.reason,
        },
    }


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


class OperatorRoute(ChatRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def handle_operator(request: Request):
            expected = getattr(request.app.state, "internal_api_token", None)
            scheme, _, token = request.headers.get("Authorization", "").partition(" ")
            if (not expected or scheme.lower() != "bearer" or not token
                    or not compare_digest(token.encode("utf-8"), expected.encode("utf-8"))):
                response = error_response(401, "unauthorized", "Требуется доступ оператора.", None)
                response.headers["WWW-Authenticate"] = "Bearer"
            else:
                response = await handle(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle_operator


AGENT_ERRORS = {
    "invalid_message": (422, "Введите непустое сообщение длиной до 12 000 символов."),
    "context_limit": (422, "Диалог стал слишком длинным. Начните новый диалог."),
    "turn_timeout": (504, "Ответ занял слишком много времени. Повторите запрос."),
    "model_unavailable": (503, "Помощник временно недоступен. Повторите запрос позже."),
    "invalid_model_protocol": (502, "Помощник не смог подготовить ответ. Повторите запрос."),
    "step_limit": (502, "Помощник не завершил подбор. Уточните вопрос и отправьте его снова."),
}


def create_chat_router(
    *, engine: ConsultationEngine, storage: ChatStorage,
    catalog_ready: Callable[[], Awaitable[bool]] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", route_class=ChatRoute)

    @router.get("/health", response_model=HealthResponse,
                responses={503: {"model": HealthResponse}})
    async def health(response: Response):
        ready = False
        if catalog_ready is not None:
            try:
                ready = await asyncio.wait_for(catalog_ready(), timeout=2) is True
            except Exception as exc:
                logger.warning("Catalog readiness check failed type=%s", type(exc).__name__)
        response.headers["Cache-Control"] = "no-store"
        if not ready:
            response.status_code = 503
        return HealthResponse(status="ready" if ready else "not_ready", catalog_ready=ready)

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

    @router.get("/conversations/{conversation_id}", response_model=ConversationHistory,
                responses={code: {"model": ChatError} for code in (404, 422, 500)})
    async def read_conversation(conversation_id: Identifier, response: Response):
        try:
            history = ConversationHistory.model_validate(await storage.read_conversation(conversation_id))
            if history.conversation_id != conversation_id:
                raise ValueError("mismatched_conversation")
            response.headers["Cache-Control"] = "no-store"
            return history
        except ConversationNotFound:
            return error_response(404, "conversation_not_found", "Диалог не найден.", None)
        except Exception as exc:
            logger.error("Conversation read error type=%s", type(exc).__name__)
            return error_response(500, "internal_error", "Не удалось загрузить историю диалога.", None)

    @router.post("/manager-requests", response_model=SavedManagerRequest,
                 responses={code: {"model": ChatError} for code in (404, 409, 422, 500)})
    async def save_manager_request(payload: ManagerRequest):
        try:
            def build_snapshot(history: ConversationHistory) -> dict:
                history = ConversationHistory.model_validate(history)
                if payload.conversation_id is not None and history.conversation_id != payload.conversation_id:
                    raise ValueError("mismatched_conversation")
                return manager_snapshot(history, payload)

            saved_id = await storage.save_manager_request(request=payload, build_snapshot=build_snapshot)
            conversation_id = payload.conversation_id
            if conversation_id is None:
                conversation_id = (await storage.read_manager_request(saved_id))["conversation_id"]
            return SavedManagerRequest(manager_request_id=saved_id, conversation_id=conversation_id)
        except ConversationNotFound:
            return error_response(404, "conversation_not_found", "Диалог не найден.", payload.request_id)
        except RequestConflict:
            return error_response(409, "request_conflict", "Этот номер запроса уже использован.", payload.request_id)
        except UnknownConversationOffer:
            return error_response(422, "unknown_offer", "Выбранный вариант отсутствует в диалоге.", payload.request_id)
        except TurnInProgress:
            return error_response(409, "turn_in_progress", "Запрос сохраняется. Повторите запрос позже.", payload.request_id)
        except Exception as exc:
            logger.error("Manager request error type=%s request_id=%r", type(exc).__name__, payload.request_id)
            return error_response(500, "internal_error", "Не удалось сохранить запрос.", payload.request_id)

    operator = APIRouter(prefix="/internal", route_class=OperatorRoute)

    @operator.get("/conversations", response_model=ConversationList)
    async def list_conversations(mode: Literal["bot", "operator"] = "bot",
                                 limit: Annotated[int, Query(ge=1, le=100)] = 100):
        try:
            return ConversationList(conversations=await storage.list_conversations(mode=mode, limit=limit))
        except Exception as exc:
            logger.error("Conversation list error type=%s", type(exc).__name__)
            return error_response(500, "internal_error", "Не удалось загрузить список диалогов.", None)

    @operator.post("/conversations/{conversation_id}/messages", response_model=SavedOperatorReply)
    async def reply_to_conversation(conversation_id: Identifier, payload: OperatorReplyRequest):
        try:
            result = SavedOperatorReply.model_validate(await storage.save_operator_reply(
                conversation_id=conversation_id, request=payload))
            if result.conversation_id != conversation_id:
                raise ValueError("mismatched_conversation")
            return result
        except ConversationNotFound:
            return error_response(404, "conversation_not_found", "Диалог не найден.", payload.request_id)
        except OperatorNotRequested:
            return error_response(409, "operator_not_requested", "Покупатель ещё не обращался к оператору.", payload.request_id)
        except RequestConflict:
            return error_response(409, "request_conflict", "Этот номер запроса уже использован.", payload.request_id)
        except TurnInProgress:
            return error_response(409, "turn_in_progress", "Диалог обновляется. Повторите тот же запрос.", payload.request_id)
        except Exception as exc:
            logger.error("Operator reply error type=%s request_id=%r", type(exc).__name__, payload.request_id)
            return error_response(500, "internal_error", "Сохранение ответа не подтверждено. Повторите запрос.", payload.request_id)

    @operator.get("/manager-requests", response_model=ManagerRequestList,
                  responses={code: {"model": ChatError} for code in (401, 422, 500)})
    async def list_manager_requests(limit: Annotated[int, Query(ge=1, le=100)] = 20):
        try:
            return ManagerRequestList(requests=await storage.list_manager_requests(limit=limit))
        except Exception as exc:
            logger.error("Manager queue read error type=%s", type(exc).__name__)
            return error_response(500, "internal_error", "Не удалось загрузить очередь.", None)

    @operator.get("/manager-requests/{manager_request_id}", response_model=ManagerRequestDetail,
                  responses={code: {"model": ChatError} for code in (401, 404, 422, 500)})
    async def read_manager_request(manager_request_id: Identifier):
        try:
            return ManagerRequestDetail.model_validate(await storage.read_manager_request(manager_request_id))
        except ManagerRequestNotFound:
            return error_response(404, "manager_request_not_found", "Заявка не найдена.", None)
        except Exception as exc:
            logger.error("Manager request read error type=%s", type(exc).__name__)
            return error_response(500, "internal_error", "Не удалось загрузить заявку.", None)

    operator.add_api_route("/conversations/{conversation_id}", read_conversation, methods=["GET"],
                           response_model=ConversationHistory,
                           responses={code: {"model": ChatError} for code in (401, 404, 422, 500)})
    router.include_router(operator)
    return router
