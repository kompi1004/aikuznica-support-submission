import test from "node:test";
import assert from "node:assert/strict";
import { ApiError } from "../lib/api.js";
import { createOperatorApi } from "../lib/operator-api.js";
import { OperatorReplies } from "../lib/operator-replies.js";
import { ChatSession } from "../lib/session.js";

const memory = () => { const data = new Map(); return { getItem: k => data.get(k), setItem: (k,v) => data.set(k,v), removeItem: k => data.delete(k) }; };
const saved = (id, text) => ({ conversation_id: id, delivery: "saved", message: { message_id: "m-" + id, role: "operator", text, created_at: "2026-11-28T00:00:00Z", offers: [], sources: [] } });

test("an unconfirmed operator reply keeps the exact request across reload and manual retry", async () => {
  const storage = memory(); const calls = [];
  const api = { async reply(...args) { calls.push(args); if (calls.length === 1) throw new ApiError("timeout", "Unconfirmed", { retryable: true }); return saved(args[0], args[1]); } };
  const first = new OperatorReplies({ api, storage, makeId: () => "original-id" });
  await assert.rejects(first.send("c1", "  Ответ покупателю  "));
  const reloaded = new OperatorReplies({ api, storage, makeId: () => assert.fail("must reuse original request_id") });
  await assert.rejects(reloaded.send("c1", "Изменённый текст"), e => e.code === "request_conflict");
  await reloaded.send("c1", "Ответ покупателю");
  assert.deepEqual(calls[0], calls[1]);
  assert.equal(reloaded.forConversation("c1"), null);
});

test("a mismatched success does not discard an operator's pending request", async () => {
  const queue = new OperatorReplies({ storage: memory(), api: { reply: async () => saved("other", "Ответ") }, makeId: () => "r" });
  await assert.rejects(queue.send("target", "Ответ"), e => e.code === "invalid_operator_response");
  assert.equal(queue.forConversation("target").request_id, "r");
});

test("parallel operator replies keep independent IDs and block a double submit in one chat", async () => {
  const finish = new Map(); let id = 0;
  const queue = new OperatorReplies({ storage: memory(), makeId: () => "r" + ++id,
    api: { reply: (cid,text) => new Promise(resolve => finish.set(cid, () => resolve(saved(cid,text)))) } });
  const first = queue.send("first", "Первый ответ"); const second = queue.send("second", "Второй ответ");
  await assert.rejects(queue.send("first", "Первый ответ"), e => e.code === "turn_in_progress");
  assert.notEqual(queue.forConversation("first").request_id, queue.forConversation("second").request_id);
  finish.get("second")(); finish.get("first")(); await Promise.all([first, second]);
  assert.equal(queue.forConversation("first"), null);
});

test("operator API lists real bot conversations and posts a protected durable reply", async () => {
  const requests = [];
  const api = createOperatorApi({ fetchImpl: async (url, options) => {
    requests.push({ url, ...options });
    return { ok: true, status: 200, json: async () => url.includes("/messages") ? saved("c1", "Ответ") : url.includes("mode=bot") ? { conversations: [{ conversation_id: "c1", mode: "bot", title: "Вопрос", preview: "Ответ ИИ", created_at: "2026-11-28", updated_at: "2026-11-28" }] } : { requests: [] } };
  } });
  await api.signIn("test-key");
  assert.equal((await api.listBotChats())[0].kind, "bot");
  const result = await api.reply("c1", "Ответ", "request-1");
  assert.equal(result.message.role, "operator");
  const post = requests.at(-1);
  assert.equal(post.method, "POST"); assert.equal(post.headers.Authorization, "Bearer test-key");
  assert.deepEqual(JSON.parse(post.body), { text: "Ответ", request_id: "request-1" });
  assert.equal(post.cache, "no-store"); assert.equal(post.credentials, "omit");
  api.signOut();
  await assert.rejects(api.reply("c1", "Ответ", "request-2"), e => e.code === "credentials_required");
});

test("operator-mode customer sends confirm only the customer bubble and quiet history brings the operator reply", async () => {
  const store = memory(); store.setItem("conversation", JSON.stringify("c1"));
  const api = {
    sendChat: async body => ({ conversation_id: "c1", message_id: "user-1", text: body.message, role: "user", mode: "operator", status: "answer", offers: [], sources: [], requirements: {} }),
    restoreConversation: async () => ({ conversation_id: "c1", mode: "operator", messages: [
      { role: "user", text: "Уточнение", message_id: "user-1" }, saved("c1", "Ответ оператора").message], requirements: {} }),
  };
  const session = new ChatSession({ api, store, makeId: () => "r1" });
  await session.submit("Уточнение");
  assert.equal(session.messages.length, 1); assert.equal(session.messages[0].role, "user");
  await session.restore({ quiet: true });
  assert.equal(session.busy, false); assert.equal(session.messages[1].role, "operator");
});

test("a late quiet history read cannot replace a new optimistic send or its final answer", async () => {
  let finishRead, finishSend;
  const store = memory(); store.setItem("conversation", JSON.stringify("c1"));
  const session = new ChatSession({ store, makeId: () => "r1", api: {
    restoreConversation: () => new Promise(resolve => { finishRead = () => resolve({ conversation_id: "c1", messages: [], requirements: {} }); }),
    sendChat: () => new Promise(resolve => { finishSend = () => resolve({ conversation_id: "c1", message_id: "a1", text: "Новый ответ", status: "answer", offers: [], sources: [], requirements: {} }); }),
  } });
  const refresh = session.restore({ quiet: true });
  const send = session.submit("Новый вопрос");
  finishRead(); await refresh;
  assert.equal(session.messages[0].text, "Новый вопрос"); assert.ok(session.pending);
  finishSend(); await send;
  assert.equal(session.messages.length, 2); assert.equal(session.messages[1].text, "Новый ответ");
});
