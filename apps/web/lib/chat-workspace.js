import { ChatSession } from "./session.js";

const compact = (value, limit) => String(value || "").replace(/\s+/g, " ").trim().slice(0, limit);
const localId = value => typeof value === "string" && /^[A-Za-z0-9_-]{1,100}$/.test(value);
const copy = value => JSON.parse(JSON.stringify(value));

// The local card ID is deliberately separate from the server's conversation_id.
// Each ChatSession keeps its own confirmed ID, pending request and saved request.
export class ChatWorkspace {
  constructor({ api, indexStore, sessionStore, legacyStore, makeId = () => crypto.randomUUID(), now = () => new Date().toISOString(), onChange = () => {} }) {
    this.api = api;
    this.indexStore = indexStore;
    this.sessionStore = sessionStore;
    this.legacyStore = legacyStore;
    this.makeId = makeId;
    this.now = now;
    this.onChange = onChange;
    this.sessions = new Map();
    this.drafts = new Map();
    this.chats = [];
    let saved;
    try { saved = JSON.parse(indexStore.getItem("index") || "null"); } catch { /* Use the previous single-chat state when no valid index exists. */ }
    let legacySeen = false;
    if (saved?.version === 1 && Array.isArray(saved.chats)) for (const item of saved.chats) {
      if (!item || !localId(item.id) || this.chats.some(row => row.id === item.id) || (item.legacy && legacySeen)) continue;
      const legacy = item.legacy === true;
      legacySeen ||= legacy;
      this.chats.push({ id: item.id, legacy, title: compact(item.title, 80) || "Новая консультация", preview: compact(item.preview, 120),
        createdAt: typeof item.createdAt === "string" && Number.isFinite(Date.parse(item.createdAt)) ? item.createdAt : now(),
        state: item.state === "busy" ? "pending" : ["pending", "saved", "error"].includes(item.state) ? item.state : "ready",
        mode: item.mode === "operator" ? "operator" : "bot" });
    }
    if (!this.chats.length) this.chats.push(this.newCard(true));
    this.activeId = this.chats.some(row => row.id === saved?.activeId) ? saved.activeId : this.chats[0].id;
    this.sync(this.activeId, this.session);
    this.persist();
  }

  newCard(legacy = false) {
    return { id: "local-" + this.makeId(), legacy, title: "Новая консультация", preview: "", createdAt: this.now(), state: "ready" };
  }

  storeFor(row) { return row.legacy ? this.legacyStore : this.sessionStore(row.id); }

  sessionFor(id) {
    if (!this.sessions.has(id)) {
      const row = this.chats.find(item => item.id === id);
      if (!row) return null;
      this.sessions.set(id, new ChatSession({ api: this.api, store: this.storeFor(row), makeId: this.makeId,
        onChange: (session, options) => { this.sync(id, session); this.persist(); this.onChange(this, id, options); } }));
    }
    return this.sessions.get(id);
  }

  get session() { return this.sessionFor(this.activeId); }
  get cards() { return copy(this.chats); }

  sync(id, session) {
    const row = this.chats.find(item => item.id === id);
    if (!row || !session) return;
    const first = session.messages.find(message => message.role === "user" && message.text);
    if (first) row.title = compact(first.text, 80);
    else if (session.pending?.kind === "manager") row.title = compact(session.pending.body.reason, 80);
    else if (row.title === "Новая консультация") {
      if (session.managerSaved) row.title = "Обращение к оператору";
      else if (session.conversationId) row.title = "Консультация";
    }
    const last = session.messages.at(-1);
    if (last) row.preview = compact(last.text, 120);
    row.state = session.busy ? "busy" : session.pending ? "pending" : session.error ? "error" : session.managerSaved?.status === "saved" ? "saved" : "ready";
    row.mode = session.mode;
  }

  persist() {
    try { this.indexStore.setItem("index", JSON.stringify({ version: 1, activeId: this.activeId, chats: this.chats })); }
    catch { /* Cards remain usable in memory when browser storage is unavailable. */ }
  }

  createChat() {
    const row = this.newCard();
    this.chats.unshift(row);
    this.activeId = row.id;
    this.sync(row.id, this.session);
    this.persist(); this.onChange(this);
    return this.session;
  }

  async activateChat(id) {
    if (!this.chats.some(row => row.id === id)) return false;
    if (id === this.activeId) return true;
    this.activeId = id;
    const active = this.session;
    this.sync(id, active);
    this.persist(); this.onChange(this);
    if (active.conversationId && !active.pending) await active.restore();
    return this.activeId === id;
  }

  async restoreActive() {
    if (this.session.conversationId && !this.session.pending) await this.session.restore();
  }

  getDraft() {
    if (this.drafts.has(this.activeId)) return this.drafts.get(this.activeId);
    try { return this.storeFor(this.chats.find(row => row.id === this.activeId)).getItem("draft") || ""; }
    catch { return ""; }
  }

  setDraft(text) {
    this.drafts.set(this.activeId, text);
    const store = this.storeFor(this.chats.find(row => row.id === this.activeId));
    try { text ? store.setItem("draft", text) : store.removeItem("draft"); } catch { /* A disabled store does not block chatting. */ }
  }
}
