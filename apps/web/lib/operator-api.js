import { ApiError } from "./api.js";

const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
const id = value => typeof value === "string" && value.length > 0 && value.length <= 128;
const metadata = value => object(value) && id(value.manager_request_id) && id(value.conversation_id) &&
  typeof value.reason === "string" && value.reason.length <= 2000 &&
  typeof value.status === "string" && value.status.length <= 64 &&
  typeof value.created_at === "string" && Number.isFinite(Date.parse(value.created_at));

export function validateRequestDetail(value, expectedId) {
  const snapshot = value?.snapshot;
  if (!metadata(value) || value.manager_request_id !== expectedId || !object(snapshot) ||
      snapshot.conversation_id !== value.conversation_id || snapshot.reason !== value.reason ||
      !Array.isArray(snapshot.messages) || !object(snapshot.requirements) || !Array.isArray(snapshot.offers) ||
      snapshot.messages.some(message => !object(message) || !["user", "assistant", "operator"].includes(message.role) || typeof message.text !== "string") ||
      snapshot.offers.some(offer => !object(offer) || !id(offer.offer_id))) {
    throw new ApiError("invalid_operator_response", "Снимок заявки не удалось прочитать.");
  }
  return value;
}

export function createOperatorApi({ baseUrl = "", fetchImpl = globalThis.fetch, timeoutMs = 20000 } = {}) {
  if (baseUrl) {
    const url = new URL(baseUrl);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new Error("Invalid operator API URL");
  }
  const base = baseUrl.replace(/\/+$/, "");
  // The operator's credential exists only in this closure; it is never persisted.
  let token = "";
  let generation = 0;
  const controllers = new Set();
  async function call(path, { history = false, body } = {}) {
    if (!token) throw new ApiError("credentials_required", "Введите ключ доступа оператора.");
    const controller = new AbortController();
    const startedAt = generation;
    controllers.add(controller);
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetchImpl(base + path, {
        method: body ? "POST" : "GET", headers: { Accept: "application/json", Authorization: "Bearer " + token,
          ...(body ? { "Content-Type": "application/json" } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {}),
        cache: "no-store", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer", signal: controller.signal,
      });
      if (startedAt !== generation) throw new ApiError("credentials_required", "Введите ключ доступа оператора.");
      if (response.status === 401 || response.status === 403) {
        token = "";
        throw new ApiError("unauthorized", "Доступ не подтверждён. Введите действующий ключ оператора.", { status: response.status });
      }
      if (response.status === 404) throw new ApiError(history ? "conversation_not_found" : "manager_request_not_found", history ? "Диалог не найден." : "Заявка с таким номером не найдена.", { status: 404 });
      if (!response.ok) {
        let problem; try { problem = await response.json(); } catch { /* Keep a safe error below. */ }
        const code = ["request_conflict", "turn_in_progress", "operator_not_requested", "invalid_request"].includes(problem?.code) ? problem.code : "operator_unavailable";
        const message = { request_conflict: "Содержание прежнего запроса не совпало. Ответ не подтверждён.",
          turn_in_progress: "Диалог обновляется. Повторите отправку того же ответа.",
          operator_not_requested: "Покупатель ещё не обращался к оператору.", invalid_request: "Проверьте текст ответа." }[code];
        throw new ApiError(code, message || "Сохранение ответа не подтверждено. Повторите запрос.", { retryable: response.status >= 500 || code === "turn_in_progress", status: response.status });
      }
      try {
        const value = await response.json();
        if (startedAt !== generation) throw new ApiError("credentials_required", "Введите ключ доступа оператора.");
        return value;
      }
      catch (error) { if (error instanceof ApiError) throw error; throw new ApiError("invalid_operator_response", "Ответ очереди не удалось прочитать."); }
    } catch (error) {
      if (startedAt !== generation) throw new ApiError("credentials_required", "Введите ключ доступа оператора.");
      if (error instanceof ApiError) throw error;
      throw new ApiError("operator_unavailable", "Очередь сейчас недоступна. Попробуйте обновить её позже.", { retryable: true });
    } finally { clearTimeout(timer); controllers.delete(controller); }
  }
  return {
    async signIn(value) {
      if (typeof value !== "string" || !value.trim() || value.length > 4096 || /[\r\n]/.test(value)) throw new ApiError("credentials_required", "Введите ключ доступа оператора.");
      token = value.trim();
      return this.list();
    },
    signOut() { token = ""; generation++; for (const controller of controllers) controller.abort(); },
    async list() {
      const value = await call("/api/v1/internal/manager-requests?limit=100");
      if (!object(value) || !Array.isArray(value.requests) || value.requests.length > 100 || value.requests.some(row => !metadata(row))) {
        throw new ApiError("invalid_operator_response", "Список заявок не удалось прочитать.");
      }
      return value.requests;
    },
    async listBotChats() {
      const value = await call("/api/v1/internal/conversations?mode=bot&limit=100");
      if (!object(value) || !Array.isArray(value.conversations) || value.conversations.length > 100 ||
          value.conversations.some(row => !object(row) || !id(row.conversation_id) || row.mode !== "bot" ||
            typeof row.title !== "string" || typeof row.preview !== "string" ||
            !Number.isFinite(Date.parse(row.created_at)) || !Number.isFinite(Date.parse(row.updated_at)))) {
        throw new ApiError("invalid_operator_response", "Список диалогов не удалось прочитать.");
      }
      return value.conversations.map(row => ({ ...row, kind: "bot", reason: row.preview }));
    },
    async reply(conversationId, text, requestId) {
      if (!id(conversationId) || !id(requestId) || typeof text !== "string" || !text.trim() || text.length > 12000) {
        throw new ApiError("invalid_request", "Введите непустой ответ до 12 000 символов.");
      }
      const value = await call("/api/v1/internal/conversations/" + encodeURIComponent(conversationId) + "/messages",
        { history: true, body: { text, request_id: requestId } });
      if (!object(value) || value.conversation_id !== conversationId || value.delivery !== "saved" ||
          !object(value.message) || !id(value.message.message_id) || value.message.role !== "operator" ||
          value.message.text !== text.trim() || !Number.isFinite(Date.parse(value.message.created_at))) {
        throw new ApiError("invalid_operator_response", "Сохранение ответа не подтверждено. Повторите тот же запрос.", { retryable: true });
      }
      return value;
    },
    async detail(requestId) {
      if (!id(requestId)) throw new ApiError("invalid_request_id", "Введите номер заявки.");
      return validateRequestDetail(await call("/api/v1/internal/manager-requests/" + encodeURIComponent(requestId)), requestId);
    },
    async conversation(conversationId) {
      if (!id(conversationId)) throw new ApiError("invalid_conversation_id", "Не удалось определить диалог.");
      const value = await call("/api/v1/internal/conversations/" + encodeURIComponent(conversationId), { history: true });
      if (!object(value) || value.conversation_id !== conversationId || !Array.isArray(value.messages) ||
          !object(value.requirements) || value.messages.some(message => !object(message) ||
            !["user", "assistant", "operator"].includes(message.role) || typeof message.text !== "string")) {
        throw new ApiError("invalid_operator_response", "Историю диалога не удалось прочитать.");
      }
      return value;
    },
  };
}
