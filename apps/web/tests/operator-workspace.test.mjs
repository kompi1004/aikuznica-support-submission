import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createOperatorDemoApi } from "../lib/operator-demo.js";
import { createOperatorApi } from "../lib/operator-api.js";
import { operatorContext } from "../lib/operator-context.js";

const records = JSON.parse(await readFile(new URL("../fixtures/operator-chats.json", import.meta.url), "utf8"));
const offers = JSON.parse(await readFile(new URL("../fixtures/catalog-offers.json", import.meta.url), "utf8"));
const memory = () => { const data = new Map(); return { getItem: key => data.get(key), setItem: (key, value) => data.set(key, value) }; };
const demo = storage => createOperatorDemoApi({ records, offers, storage, makeId: () => "reply-1", now: () => "2026-11-27T14:00:00Z" });

test("operator and bot groups are distinct and retain all turns of their own conversation", async () => {
  const api = demo(memory());
  const requests = await api.list(); const bots = await api.listBotChats();
  assert.equal(requests.length, 2); assert.equal(bots.length, 2);
  assert.ok(requests.every(row => row.kind === "operator"));
  assert.ok(bots.every(row => row.kind === "bot"));
  for (const row of [...requests, ...bots]) {
    const detail = await api.detail(row.manager_request_id || row.conversation_id);
    const history = await api.conversation(row.conversation_id);
    assert.equal(history.conversation_id, row.conversation_id);
    assert.deepEqual(history.messages, detail.snapshot.messages);
    assert.ok(history.messages.length >= 2);
  }
});

test("a local reply persists in its conversation without changing the handoff summary or another chat", async () => {
  const storage = memory(); const api = demo(storage);
  const row = (await api.list())[0]; const other = (await api.list())[1];
  const before = await api.detail(row.manager_request_id);
  const frozen = JSON.stringify(before.snapshot);
  const summary = operatorContext(before.snapshot);
  const reply = await api.reply(row.conversation_id, "  Тестовый ответ оператора  ", "request-1");
  assert.equal(reply.delivery, "local_preview");
  assert.equal(reply.message.text, "Тестовый ответ оператора");
  assert.equal((await api.conversation(row.conversation_id)).messages.length, before.snapshot.messages.length + 1);
  assert.equal(JSON.stringify((await api.detail(row.manager_request_id)).snapshot), frozen);
  assert.deepEqual(operatorContext((await api.detail(row.manager_request_id)).snapshot), summary);
  assert.equal((await api.conversation(other.conversation_id)).messages.length, (await api.detail(other.manager_request_id)).snapshot.messages.length);
  assert.equal((await demo(storage).conversation(row.conversation_id)).messages.at(-1).role, "operator");
  before.snapshot.messages[0].text = "Changed caller copy";
  assert.equal(JSON.stringify((await api.detail(row.manager_request_id)).snapshot), frozen);
});

test("repeating a local reply is idempotent and reusing its ID with a different body is rejected", async () => {
  const api = demo(memory()); const row = (await api.list())[0];
  const a = await api.reply(row.conversation_id, "Ответ", "same-id");
  const b = await api.reply(row.conversation_id, "Ответ", "same-id");
  assert.deepEqual(a, b);
  assert.equal((await api.conversation(row.conversation_id)).messages.filter(message => message.role === "operator").length, 1);
  await assert.rejects(api.reply(row.conversation_id, "Другой ответ", "same-id"), error => error.code === "request_conflict");
});

test("bot chats remain read-only and empty or oversized operator replies never enter history", async () => {
  const api = demo(memory()); const bot = (await api.listBotChats())[0]; const row = (await api.list())[0];
  await assert.rejects(api.reply(bot.conversation_id, "Ответ", "r"), error => error.code === "bot_chat");
  for (const text of ["", "   ", "a".repeat(4001)]) await assert.rejects(api.reply(row.conversation_id, text, "r"), error => error.code === "invalid_reply");
  assert.equal((await api.conversation(row.conversation_id)).messages.filter(message => message.role === "operator").length, 0);
  await assert.rejects(api.conversation("unknown"), error => error.code === "manager_request_not_found");
});

test("preview replies cannot be restored as assistant turns or attached to a bot conversation", async () => {
  const storage = memory(); const api = demo(storage);
  const row = (await api.list())[0];
  await api.reply(row.conversation_id, "Локальный ответ", "r");
  const key = "softline-operator:preview-replies:v1";
  const cached = JSON.parse(storage.getItem(key));
  cached.push({ ...cached[0], request_id: "evil-role", message: { ...cached[0].message, role: "assistant" } });
  cached.push({ ...cached[0], request_id: "wrong-chat", conversation_id: (await api.listBotChats())[0].conversation_id });
  storage.setItem(key, JSON.stringify(cached));
  assert.equal((await demo(storage).conversation(row.conversation_id)).messages.filter(message => message.role === "operator").length, 1);
});

test("current conversation history uses its protected read route and rejects a mismatched conversation", async () => {
  const calls = []; let mismatched = false;
  const api = createOperatorApi({ fetchImpl: async (url, options) => {
    calls.push({ url, options });
    return { ok: true, status: 200, json: async () => url.includes("manager-requests") ? { requests: [] } : { conversation_id: mismatched ? "other" : "c-1", messages: [{ role: "user", text: "Вопрос" }], requirements: {} } };
  } });
  await assert.rejects(api.conversation("c-1"), error => error.code === "credentials_required");
  assert.equal(calls.length, 0);
  await api.signIn("test-only-key");
  assert.equal((await api.conversation("c-1")).messages[0].text, "Вопрос");
  assert.equal(calls[1].url, "/api/v1/internal/conversations/c-1");
  assert.equal(calls[1].options.method, "GET");
  assert.equal(calls[1].options.headers.Authorization, "Bearer test-only-key");
  assert.equal(calls[1].options.cache, "no-store");
  mismatched = true;
  await assert.rejects(api.conversation("c-1"), error => error.code === "invalid_operator_response");
});
