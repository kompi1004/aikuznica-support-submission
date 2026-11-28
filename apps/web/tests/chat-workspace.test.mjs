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

test("navigation stays available while replies complete out of order in their original chats", async () => {
  const calls = []; const finish = new Map(); const history = new Map(); const changes = []; let reads = 0;
  const workspace = setup({
    sendChat(body) {
      calls.push({ ...body });
      return new Promise(resolve => finish.set(body.message, id => {
        const answer = reply(id, "Ответ: " + body.message);
        history.set(id, { conversation_id: id, messages: [{ role: "user", text: body.message }, { ...answer, role: "assistant" }], requirements: {} });
        resolve(answer);
      }));
    },
    async restoreConversation(id) { reads++; return structuredClone(history.get(id)); },
  }, { onChange: (_workspace, changedId) => changes.push(changedId) }).create();
  const first = workspace.activeId; const firstSession = workspace.session;
  const firstTurn = firstSession.submit("Первый вопрос");
  assert.equal(await firstSession.submit("Дубликат"), false);
  assert.ok(workspace.createChat()); const second = workspace.activeId; const secondSession = workspace.session;
  const secondTurn = secondSession.submit("Второй вопрос");
  assert.equal(await workspace.activateChat(first), true);
  assert.equal(workspace.session, firstSession);
  assert.equal(workspace.session.busy, true);
  assert.equal(reads, 0);
  assert.ok(workspace.createChat()); const third = workspace.activeId;
  workspace.setDraft("Черновик третьего чата");
  finish.get("Второй вопрос")("server-second"); await secondTurn;
  finish.get("Первый вопрос")("server-first"); await firstTurn;
  assert.equal(workspace.activeId, third);
  assert.equal(workspace.getDraft(), "Черновик третьего чата");
  assert.deepEqual(workspace.session.messages, []);
  assert.equal(workspace.session.error, null);
  assert.equal(firstSession.conversationId, "server-first");
  assert.equal(secondSession.conversationId, "server-second");
  assert.equal(firstSession.messages.at(-1).text, "Ответ: Первый вопрос");
  assert.equal(secondSession.messages.at(-1).text, "Ответ: Второй вопрос");
  assert.equal(workspace.cards.find(card => card.id === first).state, "ready");
  assert.equal(workspace.cards.find(card => card.id === second).state, "ready");
  assert.deepEqual(changes.slice(-2), [second, first]);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls.map(body => body.conversation_id), [null, null]);
  assert.notEqual(calls[0].request_id, calls[1].request_id);
  await workspace.activateChat(first);
  assert.equal(workspace.session.messages.at(-1).text, "Ответ: Первый вопрос");
  assert.equal(reads, 1);
});

test("a background failure and its exact retry stay in the original chat", async () => {
  const bodies = []; let rejectFirst; let finishRetry;
  const workspace = setup({
    sendChat(body) {
      bodies.push(JSON.stringify(body));
      if (bodies.length === 1) return new Promise((_resolve, reject) => { rejectFirst = reject; });
      return new Promise(resolve => { finishRetry = resolve; });
    },
  }).create();
  const first = workspace.activeId; const original = workspace.session;
  const firstTurn = original.submit("  Точный вопрос  ");
  assert.ok(workspace.createChat()); const second = workspace.activeId;
  workspace.setDraft("Другой черновик");
  rejectFirst(new ApiError("timeout", "Нет подтверждения", { retryable: true })); await firstTurn;
  assert.equal(workspace.activeId, second);
  assert.equal(workspace.session.error, null);
  assert.equal(workspace.getDraft(), "Другой черновик");
  assert.equal(workspace.cards.find(card => card.id === first).state, "pending");
  await workspace.activateChat(first);
  const retry = workspace.session.retry();
  assert.ok(workspace.createChat()); const third = workspace.activeId;
  finishRetry(reply("server-retried")); await retry;
  assert.equal(bodies[0], bodies[1]);
  assert.equal(JSON.parse(bodies[1]).conversation_id, null);
  assert.equal(workspace.activeId, third);
  assert.equal(workspace.session.managerSaved, null);
  assert.deepEqual(workspace.session.messages, []);
  assert.equal(original.messages.length, 2);
  assert.equal(original.pending, null);
});

test("a delayed history read does not take selection back after navigating away", async () => {
  let finishHistory;
  const workspace = setup({
    async sendChat() { return reply("server-history"); },
    restoreConversation(id) { return new Promise(resolve => { finishHistory = () => resolve({ conversation_id: id, messages: [{ role: "assistant", text: "История первого чата" }], requirements: {} }); }); },
  }).create();
  const first = workspace.activeId;
  await workspace.session.submit("Первый вопрос");
  workspace.createChat(); const second = workspace.activeId;
  workspace.setDraft("Черновик второго чата");
  const activating = workspace.activateChat(first);
  assert.equal(workspace.session.busy, true);
  assert.equal(await workspace.activateChat(second), true);
  finishHistory();
  assert.equal(await activating, false);
  assert.equal(workspace.activeId, second);
  assert.equal(workspace.getDraft(), "Черновик второго чата");
  assert.deepEqual(workspace.session.messages, []);
  assert.equal(workspace.sessionFor(first).messages[0].text, "История первого чата");
});

test("a background manager save keeps its receipt in the original chat", async () => {
  let finish;
  const workspace = setup({ saveManagerRequest: () => new Promise(resolve => { finish = resolve; }) }).create();
  const first = workspace.activeId; const original = workspace.session;
  const saving = original.requestOperator("Уточнить условия");
  assert.ok(workspace.createChat()); const second = workspace.activeId;
  workspace.setDraft("Черновик другого чата");
  finish({ status: "saved", manager_request_id: "saved-background", conversation_id: "manager-background" }); await saving;
  assert.equal(workspace.activeId, second);
  assert.equal(workspace.session.managerSaved, null);
  assert.equal(workspace.getDraft(), "Черновик другого чата");
  assert.equal(original.managerSaved.manager_request_id, "saved-background");
  assert.equal(workspace.cards.find(card => card.id === first).state, "saved");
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
