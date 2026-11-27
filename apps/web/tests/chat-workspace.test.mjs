import test from "node:test";
import assert from "node:assert/strict";
import { ApiError } from "../lib/api.js";
import { ChatWorkspace } from "../lib/chat-workspace.js";

const memory = () => { const data = new Map(); return { getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) }; };
const reply = (id, text = "Уточните условия.") => ({ conversation_id: id, message_id: id + "-answer", text, status: "clarify", offers: [], sources: [], requirements: {} });
function setup(api, extra = {}) {
  const indexStore = memory(); const legacyStore = memory(); const stores = new Map(); let count = 0;
  const options = { api, indexStore, legacyStore, sessionStore: id => { if (!stores.has(id)) stores.set(id, memory()); return stores.get(id); }, makeId: () => "id-" + ++count, now: () => "2026-11-27T18:00:00Z", ...extra };
  return { options, indexStore, legacyStore: options.legacyStore, create: () => new ChatWorkspace(options) };
}

test("every new-chat click adds an immediately selectable card without creating a server conversation", async () => {
  let calls = 0;
  const state = setup({ sendChat: async () => { calls++; throw Error("Unexpected API call"); }, restoreConversation: async () => { calls++; throw Error("Unexpected read"); } });
  const workspace = state.create(); const first = workspace.activeId;
  assert.equal(workspace.cards.length, 1);
  workspace.createChat(); const second = workspace.activeId;
  workspace.createChat();
  assert.equal(workspace.cards.length, 3);
  assert.notEqual(first, second);
  assert.ok(workspace.cards.every(card => card.title === "Новая консультация"));
  assert.equal(workspace.session.conversationId, null);
  await workspace.activateChat(second);
  assert.equal(workspace.session.conversationId, null);
  assert.equal(calls, 0);
});

test("separate chats keep their own server IDs, titles and history when switching", async () => {
  const history = new Map(); const bodies = [];
  const api = {
    async sendChat(body) {
      bodies.push({ ...body }); const id = body.conversation_id || "server-" + bodies.length;
      const answer = reply(id); history.set(id, { conversation_id: id, messages: [{ role: "user", text: body.message }, { ...answer, role: "assistant" }], requirements: { product: { value: body.message } } }); return answer;
    },
    async restoreConversation(id) { return structuredClone(history.get(id)); },
  };
  const workspace = setup(api).create(); const first = workspace.activeId;
  await workspace.session.submit("Нужен MDaemon"); const firstId = workspace.session.conversationId;
  workspace.createChat(); const second = workspace.activeId;
  await workspace.session.submit("Нужна программа для PDF"); const secondId = workspace.session.conversationId;
  assert.notEqual(firstId, secondId);
  assert.equal(bodies[0].conversation_id, null); assert.equal(bodies[1].conversation_id, null);
  assert.ok(!firstId.startsWith("local-"));
  await workspace.activateChat(first);
  assert.equal(workspace.session.conversationId, firstId);
  assert.equal(workspace.session.messages[0].text, "Нужен MDaemon");
  await workspace.activateChat(second);
  assert.equal(workspace.session.conversationId, secondId);
  assert.equal(workspace.session.messages[0].text, "Нужна программа для PDF");
  assert.deepEqual(workspace.cards.map(card => card.title), ["Нужна программа для PDF", "Нужен MDaemon"]);
});

test("new chats and selection cannot interrupt an active request or redirect its response", async () => {
  let finish;
  const workspace = setup({ sendChat: () => new Promise(resolve => { finish = resolve; }) }).create();
  const first = workspace.activeId; workspace.createChat(); const second = workspace.activeId;
  const pending = workspace.session.submit("Вопрос");
  assert.equal(workspace.createChat(), null);
  assert.equal(await workspace.activateChat(first), false);
  assert.equal(workspace.activeId, second);
  finish(reply("server-busy")); await pending;
  assert.equal(workspace.session.conversationId, "server-busy");
  assert.equal(workspace.cards.length, 2);
});

test("an unconfirmed chat survives creating another card, reload and exact retry with the original null", async () => {
  const bodies = []; let reads = 0;
  const state = setup({
    async sendChat(body) { bodies.push(JSON.stringify(body)); if (bodies.length === 1) throw new ApiError("timeout", "Unconfirmed", { retryable: true }); return reply("confirmed"); },
    async restoreConversation() { reads++; throw Error("Do not replace a pending request with a history read"); },
  });
  const original = state.create(); const first = original.activeId;
  await original.session.submit("  Исходный вопрос  ");
  assert.equal(original.cards[0].state, "pending");
  original.createChat();
  const reloaded = state.create();
  await reloaded.activateChat(first);
  assert.equal(reads, 0);
  assert.equal(reloaded.session.pending.body.conversation_id, null);
  await reloaded.session.retry();
  assert.equal(bodies[0], bodies[1]);
  assert.equal(reloaded.session.pending, null);
  assert.equal(reloaded.session.conversationId, "confirmed");
});

test("an unconfirmed operator request stays attached to its original card and retries without a duplicate", async () => {
  const bodies = [];
  const state = setup({ async saveManagerRequest(body) { bodies.push(JSON.stringify(body)); if (bodies.length === 1) throw new ApiError("timeout", "Unconfirmed", { retryable: true }); return { status: "saved", manager_request_id: "saved-1", conversation_id: "manager-conversation" }; } });
  const original = state.create(); const first = original.activeId;
  await original.session.requestOperator("Уточнить поставку");
  original.createChat();
  assert.equal(original.session.managerSaved, null);
  const reloaded = state.create(); await reloaded.activateChat(first); await reloaded.session.retry();
  assert.equal(bodies[0], bodies[1]);
  assert.equal(JSON.parse(bodies[1]).conversation_id, null);
  assert.equal(reloaded.session.managerSaved.manager_request_id, "saved-1");
  assert.equal(reloaded.cards.find(card => card.id === first).state, "saved");
});

test("drafts and the selected card survive reload without leaking into another chat", async () => {
  const state = setup({}); const original = state.create(); const first = original.activeId;
  original.setDraft("Черновик MDaemon"); original.createChat(); const second = original.activeId;
  assert.equal(original.getDraft(), ""); original.setDraft("Черновик PDF");
  await original.activateChat(first);
  assert.equal(original.getDraft(), "Черновик MDaemon");
  const reloaded = state.create(); assert.equal(reloaded.activeId, first);
  assert.equal(reloaded.getDraft(), "Черновик MDaemon");
  await reloaded.activateChat(second); assert.equal(reloaded.getDraft(), "Черновик PDF");
});

test("the old single conversation is adopted without losing its ID or saved operator request", async () => {
  const legacyStore = memory(); legacyStore.setItem("conversation", JSON.stringify("legacy-server-id"));
  legacyStore.setItem("managerSaved", JSON.stringify({ status: "saved", manager_request_id: "legacy-request", conversation_id: "legacy-server-id" }));
  const state = setup({ restoreConversation: async id => ({ conversation_id: id, messages: [{ role: "user", text: "Прежний диалог" }], requirements: {} }) }, { legacyStore });
  const workspace = state.create(); await workspace.restoreActive();
  assert.equal(workspace.cards.length, 1);
  assert.equal(workspace.session.conversationId, "legacy-server-id");
  assert.equal(workspace.session.managerSaved.manager_request_id, "legacy-request");
  assert.equal(workspace.cards[0].title, "Прежний диалог");
  workspace.createChat();
  assert.equal(JSON.parse(legacyStore.getItem("conversation")), "legacy-server-id");
});

test("a history error preserves the old card and ID and never creates a replacement conversation", async () => {
  const state = setup({ sendChat: async () => reply("existing-server"), restoreConversation: async () => { throw new ApiError("service_error", "404", { status: 404 }); } });
  const original = state.create(); const first = original.activeId;
  await original.session.submit("Сохранённый вопрос"); original.createChat();
  const reloaded = state.create(); await reloaded.activateChat(first);
  assert.equal(reloaded.session.conversationId, "existing-server");
  assert.equal(reloaded.session.error.code, "history_unavailable");
  assert.equal(reloaded.cards.find(card => card.id === first).title, "Сохранённый вопрос");
  assert.equal(reloaded.cards.length, 2);
});

test("cards and per-chat drafts remain usable in memory when storage is disabled", async () => {
  const broken = { getItem() { throw Error("Disabled"); }, setItem() { throw Error("Disabled"); }, removeItem() { throw Error("Disabled"); } };
  const workspace = setup({}, { indexStore: broken, legacyStore: broken, sessionStore: () => broken }).create();
  const first = workspace.activeId; workspace.setDraft("Локальный черновик");
  workspace.createChat(); assert.equal(workspace.cards.length, 2);
  await workspace.activateChat(first); assert.equal(workspace.getDraft(), "Локальный черновик");
});
