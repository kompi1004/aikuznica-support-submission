import { ApiError, validateChatReply } from "./api.js";

const isId = value => typeof value === "string" && value.length > 0 && value.length <= 128;

function read(store, key) {
  try { return JSON.parse(store.getItem(key) || "null"); } catch { return null; }
}

function validPending(value) {
  if (!value || !["chat", "manager"].includes(value.kind) || !value.body || !isId(value.body.request_id)) return false;
  if (value.kind === "chat") return (value.body.conversation_id === null || isId(value.body.conversation_id)) &&
    typeof value.body.message === "string" && value.body.message.trim() && value.body.message.length <= 12000 &&
    Object.keys(value.body).every(key => ["conversation_id", "message", "request_id"].includes(key));
  return (value.body.conversation_id === null || isId(value.body.conversation_id)) && typeof value.body.reason === "string" &&
    value.body.reason.trim().length > 0 && value.body.reason.length <= 2000 &&
    Array.isArray(value.body.offer_ids) && value.body.offer_ids.every(isId) &&
    Object.keys(value.body).every(key => ["conversation_id", "reason", "offer_ids", "request_id"].includes(key));
}

export class ChatSession {
  constructor({ api, store, makeId = () => crypto.randomUUID(), onChange = () => {} }) {
    this.api = api;
    this.store = store;
    this.makeId = makeId;
    this.onChange = onChange;
    this.conversationId = read(store, "conversation");
    if (!isId(this.conversationId)) this.conversationId = null;
    this.messages = [];
    this.requirements = {};
    this.busy = false;
    this.refreshing = false;
    this.revision = 0;
    this.mode = "bot";
    this.syncError = null;
    this.error = null;
    this.errorKind = null;
    this.managerSaved = read(store, "managerSaved");
    const pending = read(store, "pending");
    this.pending = validPending(pending) ? pending : null;
    if (this.pending) {
      this.conversationId = this.pending.body.conversation_id;
      if (this.pending.kind === "chat") this.messages.push({ role: "user", text: this.pending.body.message, clientId: this.pending.body.request_id, pending: true });
      this.error = new ApiError("pending_unconfirmed", "Последний ответ не подтверждён. Можно повторить исходный запрос.", { retryable: true });
      this.errorKind = this.pending.kind;
    }
  }

  remember(key, value) {
    try { value === null ? this.store.removeItem(key) : this.store.setItem(key, JSON.stringify(value)); } catch { /* Memory state remains usable when storage is unavailable. */ }
  }

  changed(options) { this.onChange(this, options); }

  async submit(text) {
    if (this.busy || this.pending || typeof text !== "string" || !text.trim() || text.length > 12000) return false;
    const body = { conversation_id: this.conversationId, message: text, request_id: this.makeId() };
    this.pending = { kind: "chat", body: Object.freeze(body) };
    this.messages.push({ role: "user", text, clientId: body.request_id, pending: true });
    this.remember("pending", this.pending);
    await this.sendPending();
    return true;
  }

  async sendPending() {
    if (this.busy || !this.pending) return;
    const pending = this.pending;
    this.busy = true;
    this.revision++;
    this.error = null;
    this.errorKind = null;
    this.changed();
    try {
      if (pending.kind === "chat") {
        const reply = validateChatReply(await this.api.sendChat(pending.body));
        if (pending.body.conversation_id && reply.conversation_id !== pending.body.conversation_id) {
          throw new ApiError("invalid_response", "Не удалось подтвердить ответ для текущего диалога.", { retryable: true });
        }
        if (reply.role === "user" && (reply.mode !== "operator" || reply.text !== pending.body.message)) {
          throw new ApiError("invalid_response", "Сохранение сообщения не подтверждено.", { retryable: true });
        }
        this.conversationId = reply.conversation_id;
        this.messages = this.messages.map(message => message.clientId === pending.body.request_id ? {
          ...message, pending: false, ...(reply.role === "user" ? { message_id: reply.message_id } : {}),
        } : message);
        if (reply.role !== "user" && !this.messages.some(message => message.message_id === reply.message_id)) this.messages.push({ ...reply, role: "assistant" });
        this.mode = reply.mode || this.mode;
        this.requirements = reply.requirements;
        this.remember("conversation", this.conversationId);
      } else {
        const result = await this.api.saveManagerRequest(pending.body);
        if (!isId(result.manager_request_id) || !isId(result.conversation_id) || result.status !== "saved" ||
            (pending.body.conversation_id && result.conversation_id !== pending.body.conversation_id)) {
          throw new ApiError("invalid_response", "Сохранение запроса не подтверждено.", { retryable: true });
        }
        this.conversationId = result.conversation_id;
        this.remember("conversation", this.conversationId);
        this.managerSaved = { ...result, conversationId: this.conversationId, messageId: pending.messageId };
        this.mode = result.mode || this.mode;
        this.messages = this.messages.map(message => message.message_id === pending.messageId ? { ...message, manager_saved: result } : message);
        this.remember("managerSaved", this.managerSaved);
      }
      this.pending = null;
      this.remember("pending", null);
    } catch (error) {
      this.error = error instanceof ApiError ? error : new ApiError("network_error", "Подтверждение запроса не получено. Повторите исходный запрос.", { retryable: true });
      this.errorKind = pending.kind;
    } finally {
      this.busy = false;
      this.changed();
    }
  }

  async retry() {
    if (!this.busy && this.pending && this.error?.retryable) await this.sendPending();
  }

  editPending() {
    if (this.busy || !this.pending || this.pending.kind !== "chat" || !this.error?.editable) return null;
    const { message, request_id } = this.pending.body;
    this.messages = this.messages.filter(item => item.clientId !== request_id);
    this.pending = null;
    this.error = null;
    this.errorKind = null;
    this.remember("pending", null);
    this.changed();
    return message;
  }

  async restore({ quiet = false } = {}) {
    if (this.busy || this.pending || this.refreshing || !this.conversationId) return;
    const revision = this.revision;
    const target = this.conversationId;
    this.refreshing = true;
    if (!quiet) {
      this.busy = true;
      this.error = null;
      this.errorKind = "history";
      this.changed();
    }
    try {
      const history = await this.api.restoreConversation(target);
      if (this.revision !== revision || this.conversationId !== target || (quiet && (this.busy || this.pending))) return;
      const changed = JSON.stringify(this.messages) !== JSON.stringify(history.messages) || this.mode !== (history.mode || this.mode) || this.syncError;
      this.messages = history.messages;
      this.requirements = history.requirements || {};
      this.mode = history.mode || this.mode;
      this.syncError = null;
      if (quiet && changed) this.changed({ quiet: true });
    } catch (error) {
      if (this.revision !== revision || this.conversationId !== target) return;
      if (quiet) {
        const previous = this.syncError;
        this.syncError = "Не удалось обновить переписку. Повторим обновление автоматически.";
        if (previous !== this.syncError) this.changed({ quiet: true });
      } else this.error = error instanceof ApiError && !(error.code === "service_error" && error.status === 404) ? error : new ApiError("history_unavailable", "История сейчас недоступна. Её можно попробовать загрузить позже.");
    } finally {
      this.refreshing = false;
      if (!quiet) { this.busy = false; this.changed(); }
    }
  }

  async requestManager() {
    if (this.busy || this.pending || !this.conversationId) return;
    const last = [...this.messages].reverse().find(message => message.role === "assistant");
    if (!last || last.status !== "manager_required" || this.managerSaved?.messageId === last.message_id) return;
    await this.requestOperator(last.manager_reason || "Уточнение цены и условий покупки", { messageId: last.message_id });
  }

  async requestOperator(reason, { messageId = null } = {}) {
    if (this.busy || this.pending || typeof reason !== "string" || !reason.trim() || reason.length > 2000) return false;
    const last = [...this.messages].reverse().find(message => message.role === "assistant");
    const body = {
      conversation_id: this.conversationId,
      reason: reason.trim(),
      offer_ids: [...new Set((last?.offers || []).map(offer => offer.offer_id).filter(isId))],
      request_id: this.makeId(),
    };
    this.pending = { kind: "manager", body: Object.freeze(body), messageId };
    this.remember("pending", this.pending);
    await this.sendPending();
    return true;
  }

  newConversation() {
    if (this.busy) return false;
    this.conversationId = null;
    this.messages = [];
    this.requirements = {};
    this.mode = "bot";
    this.revision++;
    this.syncError = null;
    this.pending = null;
    this.error = null;
    this.errorKind = null;
    this.managerSaved = null;
    for (const key of ["conversation", "pending", "managerSaved"]) this.remember(key, null);
    this.changed();
    return true;
  }
}
