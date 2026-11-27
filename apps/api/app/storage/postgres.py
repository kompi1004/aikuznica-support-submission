"""Persistent v1 adapter. Dedicated sessions release all reservations on disconnect."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import blake2b
import logging
from pathlib import Path
from uuid import uuid4

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..agent import AgentError
from ..api.chat import (
    ChatResponse, ConversationHistory, ConversationNotFound, HistoryMessage,
    RequestConflict, StoredTurn, TurnInProgress, UnknownConversationOffer,
)

logger = logging.getLogger(__name__)


try:
    # PR #41 owns the HTTP port exception. Keep this storage branch usable on the
    # earlier main as well, while ensuring the integrated route catches the same type.
    from ..api.chat import ManagerRequestNotFound
except ImportError:
    class ManagerRequestNotFound(LookupError):
        """The requested immutable queue record does not exist."""


def lock_key(namespace, value):
    return int.from_bytes(blake2b(f"support_chat:{namespace}:{value}".encode(),
                                 digest_size=8).digest(), "big", signed=True)


class PostgresChatStorage:
    def __init__(self, dsn):
        self.dsn = dsn

    @asynccontextmanager
    async def connect(self):
        # Never return a session with advisory locks to a pool. Closing this dedicated
        # connection also releases locks after exceptions, cancellation or process death.
        async with await AsyncConnection.connect(
            self.dsn, autocommit=True, row_factory=dict_row, connect_timeout=10,
            application_name="support-chat-storage",
        ) as connection:
            yield connection

    async def migrate(self):
        async with self.connect() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key("schema", "v1"),))
            await connection.execute(Path(__file__).with_name("schema.sql").read_text())

    async def _reserve(self, connection, namespace, value):
        row = await (await connection.execute(
            "SELECT pg_try_advisory_lock(%s) AS acquired", (lock_key(namespace, value),)
        )).fetchone()
        if not row["acquired"]:
            raise TurnInProgress

    async def _history(self, connection, conversation_id, *, lock=False):
        row = await (await connection.execute(
            "SELECT conversation_id, messages, requirements FROM support_chat.conversations "
            "WHERE conversation_id = %s" + (" FOR SHARE" if lock else ""), (conversation_id,)
        )).fetchone()
        if row is None:
            raise ConversationNotFound
        return ConversationHistory.model_validate(row)

    async def read_conversation(self, conversation_id):
        async with self.connect() as connection:
            return await self._history(connection, conversation_id)

    async def execute_turn(self, *, conversation_id, request_id, message, run):
        original = {"conversation_id": conversation_id, "message": message}
        async with self.connect() as connection:
            await self._reserve(connection, "chat-request", request_id)
            saved = await (await connection.execute(
                "SELECT * FROM support_chat.turns WHERE request_id = %s", (request_id,)
            )).fetchone()
            if saved:
                if saved["original_input"] != original:
                    raise RequestConflict
                return StoredTurn(saved["conversation_id"], saved["message_id"], saved["response"])

            target = conversation_id or str(uuid4())
            await self._reserve(connection, "conversation", target)
            history = (await self._history(connection, target) if conversation_id else
                       ConversationHistory(conversation_id=target, messages=[], requirements={}))
            try:
                # autocommit=True: SELECTs/locks above leave no open transaction during LLM I/O.
                result = await run([m.model_dump(mode="json") for m in history.messages],
                                   deepcopy(history.requirements))
            except AgentError as exc:
                # Keep known provider usage on failed attempts, without partial dialogue rows.
                try:
                    await connection.execute(
                        "INSERT INTO support_chat.turn_failures (request_id, error_code, trace, usage) "
                        "VALUES (%s, %s, %s, %s)",
                        (request_id, exc.code, Jsonb(exc.trace), Jsonb(exc.usage)),
                    )
                except Exception as storage_error:
                    logger.warning("Failed attempt metrics unavailable type=%s", type(storage_error).__name__)
                raise

            message_id = str(uuid4())
            # Validate before persisting, so invalid output cannot poison future retries.
            response = ChatResponse.model_validate({
                **result.response, "conversation_id": target, "message_id": message_id,
            }).model_dump(exclude={"conversation_id", "message_id"})
            now = datetime.now(timezone.utc)
            messages = [*history.messages,
                        HistoryMessage(message_id=str(uuid4()), role="user", text=message, created_at=now),
                        HistoryMessage(message_id=message_id, role="assistant", created_at=now,
                                       **{k: response[k] for k in
                                          ("text", "offers", "sources", "status", "manager_reason")})]
            async with connection.transaction():
                await connection.execute(
                    "INSERT INTO support_chat.conversations (conversation_id, messages, requirements) "
                    "VALUES (%s, %s, %s) ON CONFLICT (conversation_id) DO UPDATE SET "
                    "messages = EXCLUDED.messages, requirements = EXCLUDED.requirements, updated_at = now()",
                    (target, Jsonb([m.model_dump(mode="json") for m in messages]), Jsonb(response["requirements"])),
                )
                await connection.execute(
                    "INSERT INTO support_chat.turns "
                    "(request_id, original_input, conversation_id, message_id, response, trace, usage, latency_ms) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (request_id, Jsonb(original), target, message_id, Jsonb(response),
                     Jsonb(result.trace), Jsonb(result.usage), result.latency_ms),
                )
            return StoredTurn(target, message_id, response)

    async def save_manager_request(self, *, request, build_snapshot):
        original = request.model_dump(mode="json")
        async with self.connect() as connection:
            await self._reserve(connection, "manager-request", request.request_id)
            async with connection.transaction():
                saved = await (await connection.execute(
                    "SELECT manager_request_id, original_input FROM support_chat.manager_requests "
                    "WHERE request_id = %s", (request.request_id,)
                )).fetchone()
                if saved:
                    if saved["original_input"] != original:
                        raise RequestConflict
                    return saved["manager_request_id"]
                if request.conversation_id is None:
                    if request.offer_ids:
                        raise UnknownConversationOffer
                    target = str(uuid4())
                    history = ConversationHistory(conversation_id=target, messages=[], requirements={})
                else:
                    target = request.conversation_id
                    history = await self._history(connection, target, lock=True)
                snapshot = build_snapshot(history)
                if not isinstance(snapshot, dict) or snapshot.get("conversation_id") != target:
                    raise ValueError("snapshot must identify the saved conversation")
                manager_id = str(uuid4())
                if request.conversation_id is None:
                    await connection.execute(
                        "INSERT INTO support_chat.conversations (conversation_id) VALUES (%s)", (target,)
                    )
                await connection.execute(
                    "INSERT INTO support_chat.manager_requests "
                    "(manager_request_id, request_id, original_input, conversation_id, snapshot) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (manager_id, request.request_id, Jsonb(original), target, Jsonb(snapshot)),
                )
                return manager_id

    async def list_manager_requests(self, *, limit=100):
        """Return newest saved request metadata; authorization belongs to the API caller."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100")
        async with self.connect() as connection:
            rows = await (await connection.execute(
                "SELECT manager_request_id, conversation_id, original_input->>'reason' AS reason, status, created_at "
                "FROM support_chat.manager_requests ORDER BY created_at DESC, manager_request_id DESC LIMIT %s",
                (limit,),
            )).fetchall()
        return [{**row, "created_at": row["created_at"].isoformat()} for row in rows]

    async def read_manager_request(self, manager_request_id):
        """Return the original snapshot, never reconstruct it from the current conversation."""
        async with self.connect() as connection:
            row = await (await connection.execute(
                "SELECT manager_request_id, conversation_id, original_input->>'reason' AS reason, "
                "status, created_at, snapshot FROM support_chat.manager_requests WHERE manager_request_id = %s",
                (manager_request_id,),
            )).fetchone()
        if row is None:
            raise ManagerRequestNotFound
        return {**row, "created_at": row["created_at"].isoformat()}
