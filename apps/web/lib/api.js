export class ApiError extends Error {
  constructor(code, message, { retryable = false, editable = false, status = 0 } = {}) {
    super(message);
    this.code = code;
    this.retryable = retryable;
    this.editable = editable;
    this.status = status;
  }
}

const statuses = new Set(["clarify", "answer", "recommendation", "manager_required"]);
const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
const id = value => typeof value === "string" && value.length > 0 && value.length <= 128;

export function validateChatReply(reply) {
  if (!object(reply) || !id(reply.conversation_id) || !id(reply.message_id) ||
      typeof reply.text !== "string" || !statuses.has(reply.status) ||
      !Array.isArray(reply.offers) || !Array.isArray(reply.sources) || !object(reply.requirements) ||
      (reply.role != null && !["assistant", "user"].includes(reply.role)) ||
      (reply.mode != null && !["bot", "operator"].includes(reply.mode))) {
    throw new ApiError("invalid_response", "Ответ не удалось прочитать. Повторите исходный запрос.", { retryable: true });
  }
  return reply;
}

function publicError(status, body) {
  const code = object(body) && typeof body.code === "string" ? body.code : "service_error";
  const known = {
    request_conflict: ["Этот запрос уже использован для другого сообщения. Измените сообщение перед новой отправкой.", false, true],
    turn_in_progress: ["В этом диалоге ещё готовится ответ. Повторите тот же запрос немного позже.", true, false],
    conversation_not_found: ["Этот диалог больше недоступен. Начните новую консультацию.", false, false],
    invalid_request: ["Проверьте сообщение: оно не должно быть пустым или длиннее 12 000 символов.", false, true],
    unknown_offer: ["Предложения в заявке не удалось подтвердить. Обновите историю и создайте новую заявку.", false, false],
  }[code];
  if (known) return new ApiError(code, known[0], { status, retryable: known[1], editable: known[2] });
  return new ApiError(code, status >= 500 ? "Сервис временно недоступен. Ответ на последнее сообщение не подтверждён." : "Не удалось выполнить запрос. Попробуйте позже или начните новую консультацию.", { status, retryable: status >= 500 });
}

export function createApi({ baseUrl = "", fetchImpl = globalThis.fetch, timeoutMs = 70000 } = {}) {
  if (baseUrl) {
    const url = new URL(baseUrl);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
      throw new Error("API base URL must be HTTP(S), without credentials, query or fragment");
    }
  }
  const base = baseUrl.replace(/\/+$/, "");
  async function call(path, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetchImpl(base + path, {
        method: options.body ? "POST" : "GET",
        headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}) },
        ...(options.body ? { body: JSON.stringify(options.body) } : {}),
        signal: controller.signal,
      });
      let body;
      try { body = await response.json(); }
      catch { throw new ApiError("invalid_response", "Сервис вернул непонятный ответ. Подтверждение запроса не получено.", { retryable: response.status >= 500 || response.ok }); }
      if (!response.ok) throw publicError(response.status, body);
      return body;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      throw new ApiError(controller.signal.aborted ? "timeout" : "network_error",
        "Ответ не получен. Повторная отправка использует тот же запрос, чтобы избежать дубликата.", { retryable: true });
    } finally { clearTimeout(timer); }
  }
  return {
    async sendChat(body) { return validateChatReply(await call("/api/v1/chat", { body })); },
    async restoreConversation(conversationId) {
      const body = await call("/api/v1/conversations/" + encodeURIComponent(conversationId));
      if (!object(body) || !Array.isArray(body.messages) ||
          (body.conversation_id && body.conversation_id !== conversationId) ||
          (body.mode != null && !["bot", "operator"].includes(body.mode)) ||
          body.messages.some(message => !object(message) || !["user", "assistant", "operator"].includes(message.role) || typeof message.text !== "string" || !id(message.message_id))) {
        throw new ApiError("invalid_history", "Историю диалога не удалось прочитать.");
      }
      return body;
    },
    async saveManagerRequest(body) {
      const result = await call("/api/v1/manager-requests", { body });
      if (!object(result) || result.status !== "saved" || !id(result.manager_request_id) || !id(result.conversation_id) ||
          (body.conversation_id && body.conversation_id !== result.conversation_id)) {
        throw new ApiError("invalid_response", "Сохранение запроса не подтверждено. Повторите тот же запрос.", { retryable: true });
      }
      return result;
    },
  };
}
