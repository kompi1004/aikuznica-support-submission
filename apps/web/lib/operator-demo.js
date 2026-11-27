import { ApiError } from "./api.js";

const copy = value => JSON.parse(JSON.stringify(value));
const cacheKey = "softline-operator:preview-replies:v1";

// Enabled only by operator.html?demo=1. This transport never calls a real API.
export function createOperatorDemoApi({ records, offers, storage, makeId = () => crypto.randomUUID(), now = () => new Date().toISOString() }) {
  const chats = copy(records);
  for (const row of chats) {
    const hydrate = value => {
      value.offers = (value.offer_ids || []).filter(id => offers[id]).map(id => copy(offers[id]));
      delete value.offer_ids;
    };
    hydrate(row.snapshot);
    for (const message of row.snapshot.messages) hydrate(message);
  }
  let replies = [];
  try {
    const saved = JSON.parse(storage?.getItem(cacheKey) || "[]");
    if (Array.isArray(saved)) replies = saved.filter(item => item && typeof item.request_id === "string" &&
      chats.some(row => row.kind === "operator" && row.conversation_id === item.conversation_id) &&
      item.message?.role === "operator" && typeof item.message.text === "string" && item.message.text.trim() &&
      item.message.text.length <= 4000 && typeof item.message.message_id === "string" &&
      typeof item.message.created_at === "string" && Number.isFinite(Date.parse(item.message.created_at)));
  } catch { /* An invalid or unavailable cache does not prevent a local demo. */ }
  const persist = () => { try { storage?.setItem(cacheKey, JSON.stringify(replies)); } catch { /* The preview still works in this tab's memory. */ } };
  const rowFor = id => {
    const row = chats.find(item => item.manager_request_id === id || item.conversation_id === id);
    if (!row) throw new ApiError("manager_request_not_found", "Тестовый чат с таким номером не найден.");
    return row;
  };
  const metadata = row => { const { snapshot, ...value } = row; return copy(value); };
  return {
    async signIn() { return this.list(); },
    signOut() {},
    async list() { return chats.filter(row => row.kind === "operator").map(metadata); },
    async listBotChats() { return chats.filter(row => row.kind === "bot").map(metadata); },
    async detail(id) { return copy(rowFor(id)); },
    async conversation(id) {
      const row = rowFor(id);
      return { conversation_id: row.conversation_id, messages: copy([...row.snapshot.messages, ...replies.filter(item => item.conversation_id === row.conversation_id).map(item => item.message)]), requirements: copy(row.snapshot.requirements) };
    },
    async reply(conversationId, text, requestId) {
      const row = rowFor(conversationId);
      if (row.kind !== "operator") throw new ApiError("bot_chat", "В этом чате с покупателем пока общается ИИ.");
      if (typeof text !== "string" || !text.trim() || text.trim().length > 4000 || typeof requestId !== "string" || !requestId) throw new ApiError("invalid_reply", "Введите ответ длиной от 1 до 4000 символов.");
      const existing = replies.find(item => item.request_id === requestId);
      if (existing && (existing.conversation_id !== conversationId || existing.message.text !== text.trim())) throw new ApiError("request_conflict", "Содержание тестового ответа изменилось.");
      if (existing) return copy({ conversation_id: conversationId, message: existing.message, delivery: "local_preview" });
      const message = { role: "operator", text: text.trim(), message_id: "demo-operator-" + makeId(), created_at: now(), offers: [], sources: [] };
      replies.push({ conversation_id: conversationId, request_id: requestId, message });
      persist();
      return copy({ conversation_id: conversationId, message, delivery: "local_preview" });
    },
  };
}
