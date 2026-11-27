import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { ApiError, createApi } from "../lib/api.js";
import { ChatSession } from "../lib/session.js";
import { createDemoApi } from "../lib/demo.js";
import { availabilityLabel, knownParams, priceLabel, safeUrl } from "../lib/presentation.js";

const memory = () => {
  const values = new Map();
  return { getItem: key => values.get(key) || null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) };
};
const reply = (overrides = {}) => ({ conversation_id: "conversation-1", message_id: "message-1", text: "Уточните количество.", status: "clarify", offers: [], sources: [], requirements: {}, manager_reason: null, ...overrides });
const ids = () => { let count = 0; return () => "request-" + ++count; };

test("unknown and zero prices stay separate from availability", () => {
  for (const price of [null, "0", "0.00", "NaN", "-1", "1e3"]) assert.equal(priceLabel({ price, availability: true }).known, false);
  assert.equal(priceLabel({ price: "5020.00", currency: "RUR", availability: false }).text, "5\u00a0020,00\u00a0₽");
  assert.match(availabilityLabel(false), /не подтверждена/);
  assert.match(availabilityLabel(true), /нужно подтвердить/);
});

test("large decimal prices are displayed without float rounding", () => {
  assert.equal(priceLabel({ price: "9999999999999999.01", currency: "RUB" }).text, "9\u00a0999\u00a0999\u00a0999\u00a0999\u00a0999,01\u00a0₽");
});

test("untrusted URLs and placeholder parameters are not presented as facts", () => {
  for (const value of ["javascript:alert(1)", "data:text/html,x", "https://user:secret@example.com", "/relative", null]) assert.equal(safeUrl(value), null);
  assert.equal(safeUrl("https://store.softline.ru/item/"), "https://store.softline.ru/item/");
  assert.deepEqual(knownParams({ version: "другое или отсутствует", platform: "Не определено", count: "10" }), [["count", "10"]]);
});

test("network retry preserves request_id and the original null conversation", async () => {
  const calls = [];
  let attempts = 0;
  const api = { async sendChat(body) { calls.push(JSON.stringify(body)); if (++attempts === 1) throw new ApiError("timeout", "No confirmation", { retryable: true }); return reply(); } };
  const store = memory();
  const session = new ChatSession({ api, store, makeId: ids() });
  await session.submit("  Нужен MDaemon.  ");
  assert.equal(session.pending.body.conversation_id, null);
  assert.equal(session.messages[0].pending, true);
  const reloaded = new ChatSession({ api, store, makeId: () => { throw Error("Retry must not create a new ID"); } });
  await reloaded.retry();
  assert.equal(calls.length, 2);
  assert.equal(calls[0], calls[1]);
  assert.equal(JSON.parse(calls[1]).message, "  Нужен MDaemon.  ");
  assert.equal(reloaded.conversationId, "conversation-1");
  assert.equal(reloaded.pending, null);
  assert.equal(reloaded.messages.length, 2);
});

test("following turns retain conversation ID and use a new request ID", async () => {
  const calls = [];
  const api = { async sendChat(body) { calls.push({ ...body }); return reply({ message_id: "message-" + calls.length }); } };
  const session = new ChatSession({ api, store: memory(), makeId: ids() });
  await session.submit("Mdaemon");
  await session.submit("10 пользователей");
  assert.equal(calls[1].conversation_id, calls[0].conversation_id || "conversation-1");
  assert.notEqual(calls[0].request_id, calls[1].request_id);
});

test("double submit and reset during an active request do not create duplicates", async () => {
  let resolve;
  let count = 0;
  const api = { sendChat() { count++; return new Promise(done => { resolve = done; }); } };
  const session = new ChatSession({ api, store: memory(), makeId: ids() });
  const first = session.submit("first");
  assert.equal(await session.submit("second"), false);
  assert.equal(session.newConversation(), false);
  assert.equal(count, 1);
  resolve(reply());
  await first;
});

test("a response for another conversation is not silently accepted", async () => {
  const store = memory();
  store.setItem("conversation", JSON.stringify("known-conversation"));
  const session = new ChatSession({ api: { sendChat: async () => reply() }, store, makeId: ids() });
  await session.submit("Question");
  assert.equal(session.conversationId, "known-conversation");
  assert.equal(session.error.code, "invalid_response");
  assert.ok(session.pending);
});

test("invalid_request can be edited while ambiguous outcomes keep their payload", async () => {
  const api = { async sendChat() { throw new ApiError("invalid_request", "Fix it", { editable: true }); } };
  const session = new ChatSession({ api, store: memory(), makeId: ids() });
  await session.submit("draft");
  assert.equal(session.editPending(), "draft");
  assert.equal(session.pending, null);
  assert.equal(session.messages.length, 0);
});

test("manager status is saved only on a confirmed saved response and deduplicated", async () => {
  const bodies = [];
  const api = {
    sendChat: async () => reply({ status: "manager_required", manager_reason: "Unknown price", offers: [{ offer_id: "424574", price: null }] }),
    saveManagerRequest: async body => { bodies.push({ ...body }); return { status: "saved", manager_request_id: "request-saved", conversation_id: "conversation-1" }; },
  };
  const session = new ChatSession({ api, store: memory(), makeId: ids() });
  await session.submit("Angie price");
  assert.equal(session.managerSaved, null);
  await session.requestManager();
  await session.requestManager();
  assert.equal(bodies.length, 1);
  assert.deepEqual(Object.keys(bodies[0]).sort(), ["conversation_id", "offer_ids", "reason", "request_id"]);
  assert.equal(session.managerSaved.status, "saved");
});

test("manager retry preserves its body and does not treat another status as saved", async () => {
  let count = 0;
  const bodies = [];
  const api = {
    sendChat: async () => reply({ status: "manager_required" }),
    saveManagerRequest: async body => { bodies.push(JSON.stringify(body)); return ++count === 1 ? { status: "queued", manager_request_id: "x" } : { status: "saved", manager_request_id: "x", conversation_id: "conversation-1" }; },
  };
  const session = new ChatSession({ api, store: memory(), makeId: ids() });
  await session.submit("price");
  await session.requestManager();
  assert.equal(session.managerSaved, null);
  await session.retry();
  assert.equal(bodies[0], bodies[1]);
  assert.equal(session.managerSaved.status, "saved");
});

test("an unconfirmed manager request survives reload and confirms the same saved request", async () => {
  const store = memory();
  const bodies = [];
  const api = {
    sendChat: async () => reply({ status: "manager_required", offers: [{ offer_id: "424574" }] }),
    saveManagerRequest: async body => {
      bodies.push(JSON.stringify(body));
      if (bodies.length === 1) throw new ApiError("network_error", "No confirmation", { retryable: true });
      return { status: "saved", manager_request_id: "saved-on-server", conversation_id: "conversation-1" };
    },
  };
  const original = new ChatSession({ api, store, makeId: ids() });
  await original.submit("Angie price");
  await original.requestManager();
  assert.equal(original.managerSaved, null);
  const reloaded = new ChatSession({ api, store, makeId: () => { throw Error("Retry must retain the ID"); } });
  await reloaded.retry();
  assert.equal(bodies[0], bodies[1]);
  assert.equal(reloaded.pending, null);
  assert.equal(reloaded.managerSaved.manager_request_id, "saved-on-server");
  assert.equal(reloaded.managerSaved.messageId, "message-1");
});

test("history restoration preserves the existing ID on an unavailable endpoint", async () => {
  const store = memory(); store.setItem("conversation", JSON.stringify("existing"));
  const session = new ChatSession({ api: { restoreConversation: async () => { throw new ApiError("service_error", "404", { status: 404 }); } }, store });
  await session.restore();
  assert.equal(session.conversationId, "existing");
  assert.equal(session.error.code, "history_unavailable");
});

test("API sends the agreed JSON body and maps turn_in_progress to a manual retry", async () => {
  let call;
  const api = createApi({ fetchImpl: async (url, options) => { call = { url, options }; return { ok: false, status: 409, json: async () => ({ code: "turn_in_progress", message: "busy", request_id: "r" }) }; } });
  const body = { conversation_id: null, message: "text", request_id: "r" };
  await assert.rejects(api.sendChat(body), error => error.code === "turn_in_progress" && error.retryable);
  assert.equal(call.url, "/api/v1/chat");
  assert.deepEqual(JSON.parse(call.options.body), body);
});

test("API base URL refuses credentials and malformed successful replies", async () => {
  assert.throws(() => createApi({ baseUrl: "https://user:secret@example.com/" }));
  const api = createApi({ fetchImpl: async () => ({ ok: true, status: 200, json: async () => ({ text: "missing fields" }) }) });
  await assert.rejects(api.sendChat({}), error => error.code === "invalid_response" && error.retryable);
});

test("scripted demo passes two MDaemon turns and restores their conversation", async () => {
  const offers = JSON.parse(await readFile(new URL("../fixtures/catalog-offers.json", import.meta.url), "utf8"));
  const storage = memory();
  const api = createDemoApi({ offers, storage, makeId: ids(), delayMs: 0 });
  const session = new ChatSession({ api, store: storage, makeId: ids() });
  await session.submit("Нужен MDaemon Messaging Server с обновлениями на год.");
  const conversationId = session.conversationId;
  assert.equal(session.messages.at(-1).status, "clarify");
  await session.submit("10 пользователей");
  assert.equal(session.conversationId, conversationId);
  assert.equal(session.messages.at(-1).offers[0].offer_id, "19575");
  assert.ok(session.messages.at(-1).sources.length);
  const reloaded = new ChatSession({ api: createDemoApi({ offers, storage, delayMs: 0 }), store: storage });
  await reloaded.restore();
  assert.equal(reloaded.messages.length, 4);
  assert.equal(reloaded.conversationId, conversationId);
  await session.submit("Какая цена Angie PRO?");
  assert.equal(session.messages.at(-1).status, "manager_required");
  assert.equal(session.messages.at(-1).offers[0].offer_id, "424574");
});
