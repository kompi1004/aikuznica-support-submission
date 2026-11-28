import { ApiError } from "./api.js";

// Only unconfirmed request bodies are kept; never the operator credential.
export class OperatorReplies {
  constructor({ api, storage, key = "softline-support:operator-pending", makeId = () => crypto.randomUUID() }) {
    this.api = api; this.storage = storage; this.key = key; this.makeId = makeId;
    this.pending = new Map(); this.inFlight = new Set();
    try {
      const saved = JSON.parse(storage?.getItem(key) || "[]");
      if (Array.isArray(saved)) for (const [id, item] of saved) {
        if (typeof id === "string" && id.length > 0 && id.length <= 128 && item &&
            typeof item.text === "string" && item.text.trim() && item.text.length <= 12000 &&
            typeof item.request_id === "string" && item.request_id.length > 0 && item.request_id.length <= 128) {
          this.pending.set(id, Object.freeze({ text: item.text, request_id: item.request_id }));
        }
      }
    } catch { /* Invalid or disabled browser storage does not prevent sending. */ }
  }
  save() { try { this.storage?.setItem(this.key, JSON.stringify([...this.pending])); } catch { /* Keep in memory. */ } }
  forConversation(id) { return this.pending.get(id) || null; }
  async send(id, text) {
    if (typeof text !== "string" || !text.trim() || text.length > 12000) throw new ApiError("invalid_request", "Введите непустой ответ до 12 000 символов.");
    if (this.inFlight.has(id)) throw new ApiError("turn_in_progress", "Ответ уже сохраняется.");
    let body = this.pending.get(id);
    if (body && body.text !== text.trim()) throw new ApiError("request_conflict", "Сначала повторите исходный неподтверждённый ответ.");
    if (!body) { body = Object.freeze({ text: text.trim(), request_id: this.makeId() }); this.pending.set(id, body); this.save(); }
    this.inFlight.add(id);
    try {
      const result = await this.api.reply(id, body.text, body.request_id);
      if (result?.conversation_id !== id || result.delivery !== "saved" || result.message?.role !== "operator" ||
          typeof result.message.message_id !== "string" || !result.message.message_id || result.message.text !== body.text) {
        throw new ApiError("invalid_operator_response", "Сохранение ответа не подтверждено.", { retryable: true });
      }
      this.pending.delete(id); this.save();
      return result;
    } finally { this.inFlight.delete(id); }
  }
}
