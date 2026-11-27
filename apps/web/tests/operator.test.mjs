import test from "node:test";
import assert from "node:assert/strict";
import { ApiError, createApi } from "../lib/api.js";
import { ChatSession } from "../lib/session.js";
import { createOperatorApi } from "../lib/operator-api.js";
import { operatorContext } from "../lib/operator-context.js";

const memory = () => {
  const data = new Map();
  return { getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) };
};
const saved = { status: "saved", manager_request_id: "saved-1", conversation_id: "conversation-1" };
const row = { ...saved, reason: "Помощь с тендером", created_at: "2026-11-27T10:00:00+00:00" };
const detail = { ...row, snapshot: { conversation_id: row.conversation_id, messages: [], offers: [], requirements: {}, reason: row.reason } };
const response = (value, status = 200) => ({ ok: status === 200, status, json: async () => value });

test("direct request before chat calls only the queue and adopts its confirmed conversation", async () => {
  const calls = [];
  const api = { sendChat() { throw Error("Must not call the model route"); }, async saveManagerRequest(body) { calls.push(body); return saved; } };
  const session = new ChatSession({ api, store: memory(), makeId: () => "direct-request" });
  assert.equal(calls.length, 0);
  assert.equal(await session.requestOperator("  Помощь с тендером  "), true);
  assert.deepEqual(calls, [{ conversation_id: null, reason: "Помощь с тендером", offer_ids: [], request_id: "direct-request" }]);
  assert.equal(session.conversationId, "conversation-1");
  assert.equal(session.managerSaved.manager_request_id, "saved-1");
  assert.equal(session.messages.length, 0);
});

test("a direct request is allowed after every assistant status", async () => {
  for (const status of ["clarify", "answer", "recommendation", "manager_required"]) {
    const bodies = [];
    const store = memory(); store.setItem("conversation", JSON.stringify("conversation-1"));
    const session = new ChatSession({ api: { saveManagerRequest: async body => { bodies.push(body); return saved; } }, store, makeId: () => status });
    session.messages = [{ role: "assistant", message_id: "m", text: "Текст", status, offers: [{ offer_id: "19575", price: "999.00" }] }];
    await session.requestOperator("Ответ в чате не помог");
    assert.deepEqual(bodies[0].offer_ids, ["19575"]);
    assert.deepEqual(Object.keys(bodies[0]).sort(), ["conversation_id", "offer_ids", "reason", "request_id"]);
    assert.equal(session.managerSaved.status, "saved");
  }
});

test("direct request retry after reload retains the original null and identical request body", async () => {
  const bodies = []; const store = memory();
  const api = { async saveManagerRequest(body) { bodies.push(JSON.stringify(body)); if (bodies.length === 1) throw new ApiError("timeout", "Unconfirmed", { retryable: true }); return saved; } };
  const first = new ChatSession({ api, store, makeId: () => "retry-original" });
  await first.requestOperator("Уточнить поставку");
  assert.equal(first.managerSaved, null);
  const second = new ChatSession({ api, store, makeId: () => { throw Error("Must reuse original ID"); } });
  await second.retry();
  assert.equal(bodies[0], bodies[1]);
  assert.equal(JSON.parse(bodies[1]).conversation_id, null);
  assert.equal(second.conversationId, saved.conversation_id);
  assert.equal(second.managerSaved.manager_request_id, saved.manager_request_id);
});

test("empty reasons and double clicks do not create requests", async () => {
  let finish; let count = 0;
  const api = { saveManagerRequest() { count++; return new Promise(resolve => { finish = resolve; }); } };
  const session = new ChatSession({ api, store: memory(), makeId: () => "r" });
  assert.equal(await session.requestOperator(" "), false);
  assert.equal(await session.requestOperator("a".repeat(2001)), false);
  const pending = session.requestOperator("Помощь");
  assert.equal(await session.requestOperator("Помощь"), false);
  assert.equal(count, 1);
  finish(saved); await pending;
});

test("queue responses require saved plus both IDs and the matching active conversation", async () => {
  for (const value of [{ ...saved, status: "queued" }, { ...saved, conversation_id: undefined }, { ...saved, conversation_id: "other" }]) {
    const store = memory(); store.setItem("conversation", JSON.stringify("conversation-1"));
    const session = new ChatSession({ api: { saveManagerRequest: async () => value }, store, makeId: () => "r" });
    await session.requestOperator("Помощь");
    assert.equal(session.managerSaved, null);
    assert.equal(session.error.code, "invalid_response");
    assert.ok(session.pending);
  }
  const api = createApi({ fetchImpl: async () => response({ status: "saved", manager_request_id: "x" }) });
  await assert.rejects(api.saveManagerRequest({ conversation_id: null }), error => error.code === "invalid_response");
});

test("operator waits for a credential, sends Bearer only in headers and uses no-store", async () => {
  const calls = [];
  const api = createOperatorApi({ fetchImpl: async (url, options) => { calls.push({ url, options }); return response(url.includes("?limit") ? { requests: [row] } : detail); } });
  await assert.rejects(api.list(), error => error.code === "credentials_required");
  assert.equal(calls.length, 0);
  assert.deepEqual(await api.signIn("test-only-credential"), [row]);
  assert.equal((await api.detail(row.manager_request_id)).snapshot.messages.length, 0);
  assert.match(calls[1].url, /internal\/manager-requests\/saved-1$/);
  for (const call of calls) {
    assert.equal(call.options.headers.Authorization, "Bearer test-only-credential");
    assert.equal(call.options.cache, "no-store");
    assert.equal(call.options.redirect, "error");
    assert.equal(call.options.credentials, "omit");
    assert.ok(!call.url.includes("credential"));
  }
  api.signOut();
  await assert.rejects(api.list(), error => error.code === "credentials_required");
  assert.equal(calls.length, 2);
});

test("a rejected credential is forgotten and does not retry automatically", async () => {
  let count = 0;
  const api = createOperatorApi({ fetchImpl: async () => { count++; return response({}, 401); } });
  await assert.rejects(api.signIn("invalid-test-key"), error => error.code === "unauthorized");
  await assert.rejects(api.list(), error => error.code === "credentials_required");
  assert.equal(count, 1);
});

test("logout discards a late response even when a transport ignores abort", async () => {
  let finish;
  const api = createOperatorApi({ fetchImpl: () => new Promise(resolve => { finish = resolve; }) });
  const pending = api.signIn("test-key"); api.signOut();
  finish(response({ requests: [row] }));
  await assert.rejects(pending, error => error.code === "credentials_required");
});

test("operator refuses mixed snapshots and never substitutes live conversation history", async () => {
  const paths = [];
  const api = createOperatorApi({ fetchImpl: async url => { paths.push(url); return response(url.includes("?limit") ? { requests: [row] } : { ...detail, snapshot: { ...detail.snapshot, conversation_id: "other" } }); } });
  await api.signIn("test-key");
  await assert.rejects(api.detail(row.manager_request_id), error => error.code === "invalid_operator_response");
  assert.ok(paths.every(path => !path.includes("/conversations/")));
});

test("unknown request number stays an error with no synthetic card", async () => {
  const api = createOperatorApi({ fetchImpl: async url => response(url.includes("?limit") ? { requests: [] } : {}, url.includes("?limit") ? 200 : 404) });
  await api.signIn("test-key");
  await assert.rejects(api.detail("missing"), error => error.code === "manager_request_not_found");
});

test("operator context preserves 500 ARM devices and the server's uncertainty without inferring compatibility", () => {
  const snapshot = {
    requirements: {
      product: { value: "РЕД ОС", evidence_quote: "Нужна РЕД ОС" },
      quantity: { value: "500", evidence_quote: "500 ARM-планшетов" },
      platform: { value: "ARM-планшеты", evidence_quote: "500 ARM-планшетов" },
    },
    messages: [{ role: "assistant", manager_reason: "Проверить совместимость конкретных моделей устройств и лицензирование всего парка." }],
    reason: "Помощь с выбором лицензий на весь парк",
  };
  const context = operatorContext(snapshot);
  assert.equal(context.known.find(item => item.label === "Количество").value, "500");
  assert.equal(context.known.find(item => item.label === "Платформа").value, "ARM-планшеты");
  assert.equal(context.needsCheck, snapshot.messages[0].manager_reason);
  assert.equal(context.question, snapshot.reason);
  assert.equal(operatorContext({ requirements: {}, messages: [], reason: "Помощь" }).needsCheck, null);
  assert.deepEqual(snapshot.requirements.quantity, { value: "500", evidence_quote: "500 ARM-планшетов" });
});

test("operator consumes the optional server brief and keeps legacy requirements when it is partial", () => {
  const context = operatorContext({
    requirements: { devices: { value: "500", evidence_quote: "500 планшетов" } },
    messages: [{ role: "user", text: "Предыдущий вопрос" }, { role: "assistant", manager_reason: "Старое основание" }],
    reason: "Прямая причина клиента",
    operator_brief: { known_requirements: { architecture: "ARM", product: "РЕД ОС" }, customer_question: "Можно одну лицензию на все?", question_for_operator: "Проверить модели планшетов и лицензирование 500 устройств." },
  });
  assert.equal(context.known.find(item => item.label === "Количество устройств").value, "500");
  assert.equal(context.known.find(item => item.label === "Архитектура").value, "ARM");
  assert.equal(context.customerQuestion, "Можно одну лицензию на все?");
  assert.equal(context.question, "Проверить модели планшетов и лицензирование 500 устройств.");
  assert.equal(context.needsCheck, context.question);
  assert.equal(operatorContext({ reason: "Тендер", messages: [], operator_brief: { customer_question: null, question_for_operator: "Тендер", known_requirements: {} } }).customerQuestion, null);
});
