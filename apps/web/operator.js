import { ApiError } from "./lib/api.js";
import { createOperatorApi } from "./lib/operator-api.js";
import { createOperatorDemoApi } from "./lib/operator-demo.js";
import { el, link, offerCard } from "./lib/view.js";
import { operatorContext } from "./lib/operator-context.js";
import { OperatorReplies } from "./lib/operator-replies.js";

const $ = id => document.getElementById(id);
const demo = new URL(location.href).searchParams.get("demo") === "1";
const wide = matchMedia("(min-width:860px)");
let api = createOperatorApi({ baseUrl: window.SUPPORT_CONFIG?.apiBaseUrl || "" });
let authenticated = false;
let busy = false;
let epoch = 0;
let requests = [];
let botChats = [];
let selected = null;
const drafts = new Map();
let replyStorage; try { replyStorage = sessionStorage; } catch { /* Keep requests in memory. */ }
const replies = new OperatorReplies({ api, storage: replyStorage,
  key: "softline-support:operator-pending:" + (window.SUPPORT_CONFIG?.apiBaseUrl || location.origin) });
let polling = false;
const timeLabel = value => Number.isFinite(Date.parse(value)) ? new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" }).format(new Date(value)) : "";
const dateLabel = value => Number.isFinite(Date.parse(value)) ? new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short" }).format(new Date(value)) : "";
const keyFor = row => row.manager_request_id || row.conversation_id;

function positionSummary() {
  if (wide.matches) {
    if ($("summary-dialog").open) $("summary-dialog").close();
    $("summary-column").append($("summary-panel"));
  } else $("summary-dialog").append($("summary-panel"));
}
positionSummary();
wide.addEventListener("change", positionSummary);

function controls() {
  for (const id of ["sign-in", "refresh-queue", "find-request"]) $(id).disabled = busy;
  $("operator-loading").hidden = !busy;
  $("login-panel").hidden = authenticated;
  $("queue-panel").hidden = !authenticated;
  $("refresh-queue").hidden = !authenticated;
  $("sign-out").hidden = !authenticated || demo;
  $("summary-toggle").disabled = !selected || busy;
  for (const button of document.querySelectorAll(".chat-list button")) button.disabled = busy;
  const canReply = authenticated && selected?.kind === "operator";
  const pending = !demo && selected && replies.forConversation(selected.conversation_id);
  $("operator-message").disabled = !canReply || busy || Boolean(pending);
  $("send-reply").disabled = !canReply || busy || !$("operator-message").value.trim();
  $("send-reply").textContent = pending ? "Повторить отправку" : "Отправить";
  $("reply-note").textContent = !selected ? "Выберите обращение к оператору." :
    selected.kind === "bot" ? "С покупателем пока общается ИИ. Этот чат доступен для просмотра." :
    !demo ? pending ? "Ответ ещё не подтверждён. Повтор использует тот же запрос." : "Ответ сохраняется в переписке покупателя." :
    "Тестовый ответ · Enter — отправить · Shift + Enter — новая строка";
}

function clearSelection(text = "Выберите чат слева.") {
  selected = null;
  $("conversation-title").textContent = "Диалог с покупателем";
  $("conversation-subtitle").textContent = text;
  $("conversation-log").replaceChildren(el("p", "detail-placeholder", text));
  $("request-detail").replaceChildren(el("p", "detail-placeholder", "Здесь появится то, что уже выяснил ИИ-помощник."));
  $("summary-timing").textContent = "На момент обращения";
  $("operator-message").value = "";
  $("reply-result").hidden = true;
}
function clearData() {
  requests = []; botChats = []; drafts.clear();
  $("request-list").replaceChildren(); $("bot-list").replaceChildren();
  $("request-number").value = "";
  $("queue-count").textContent = "0"; $("bot-count").textContent = "0";
  $("queue-panel").dataset.mobileView = "list";
  if ($("summary-dialog").open) $("summary-dialog").close();
  clearSelection();
}
function signOut() {
  api.signOut(); epoch++; busy = false; authenticated = false;
  $("operator-key").value = "";
  $("operator-error").hidden = true;
  clearData(); controls();
}

async function perform(action) {
  if (busy) return;
  const startedAt = ++epoch;
  const current = () => startedAt === epoch;
  busy = true;
  $("operator-error").hidden = true;
  controls();
  try { await action(current); }
  catch (error) {
    if (!current()) return;
    if (["unauthorized", "credentials_required"].includes(error.code)) signOut();
    $("operator-error").textContent = error.message || "Не удалось загрузить чаты.";
    $("operator-error").hidden = false;
  } finally { if (current()) busy = false; controls(); }
}

function renderGroup(rows, listId, emptyId, countId) {
  const query = $("request-number").value.trim().toLocaleLowerCase("ru-RU");
  const matching = rows.filter(row => [row.title, row.reason, row.manager_request_id, row.conversation_id].some(value => String(value || "").toLocaleLowerCase("ru-RU").includes(query)));
  $(countId).textContent = matching.length === rows.length ? String(rows.length) : matching.length + "/" + rows.length;
  $(emptyId).hidden = matching.length !== 0;
  $(emptyId).textContent = query ? "Совпадений в этом списке нет." : listId === "request-list" ? "Обращений к оператору пока нет." : "Активных чатов бота пока нет.";
  $(listId).replaceChildren(...matching.map(row => {
    const item = el("li");
    const button = el("button", "queue-item");
    button.type = "button"; button.dataset.chatId = keyFor(row);
    button.disabled = busy;
    button.setAttribute("aria-pressed", String(Boolean(selected && keyFor(selected) === keyFor(row))));
    const top = el("span", "queue-item-top");
    top.append(el("strong", "queue-number", row.title || "Обращение " + row.manager_request_id), el("span", "queue-time", timeLabel(row.created_at)));
    const reason = el("span", "queue-reason", row.reason || row.preview || ""); reason.title = row.reason || row.preview || "";
    button.append(top, reason, el("span", "queue-meta", row.manager_request_id || "Диалог с ИИ"));
    button.addEventListener("click", () => perform(current => loadChat(row, current, true)));
    item.append(button); return item;
  }));
}
function renderLists() {
  renderGroup(requests, "request-list", "queue-empty", "queue-count");
  renderGroup(botChats, "bot-list", "bot-empty", "bot-count");
  $("bot-unavailable").hidden = true;
}

function messageElement(message) {
  const item = el("article", "operator-message " + message.role);
  const meta = el("div", "operator-message-meta");
  meta.append(el("p", "message-label", message.role === "user" ? "Покупатель" : message.role === "operator" ? "Оператор · вы" : "ИИ-помощник"));
  if (timeLabel(message.created_at)) {
    const time = el("time", "", timeLabel(message.created_at)); time.dateTime = message.created_at; meta.append(time);
  }
  item.append(meta, el("p", "message-text", message.text));
  if (Array.isArray(message.offers) && message.offers.length) {
    const details = el("details", "message-products");
    details.append(el("summary", "", "Предложения из каталога · " + message.offers.length));
    for (const offer of message.offers) if (offer && typeof offer === "object") details.append(offerCard(offer));
    item.append(details);
  }
  for (const source of Array.isArray(message.sources) ? message.sources : []) {
    if (source && typeof source === "object") item.append(link("source-link", source.title || source.service || "Источник", source.url));
  }
  return item;
}

function renderConversation() {
  $("conversation-title").textContent = selected.title || "Обращение " + selected.manager_request_id;
  $("conversation-subtitle").textContent = selected.kind === "bot" ? "С покупателем общается ИИ" :
    (selected.historyFallback ? "Сохранённая история на момент обращения" : "Весь доступный диалог") + " · " + selected.manager_request_id;
  const nodes = [];
  const snapshot = selected.snapshot;
  const prefixMatches = snapshot.messages.every((message, index) => selected.messages[index]?.role === message.role && selected.messages[index]?.text === message.text);
  const divider = () => el("p", "handoff-divider", "Обращение к оператору · " + timeLabel(selected.created_at));
  for (const [index, message] of selected.messages.entries()) {
    if (selected.kind === "operator" && prefixMatches && index === snapshot.messages.length) nodes.push(divider());
    nodes.push(messageElement(message));
  }
  if (selected.kind === "operator" && prefixMatches && selected.messages.length === snapshot.messages.length) nodes.push(divider());
  if (!selected.messages.length) nodes.unshift(el("p", "detail-placeholder", "Покупатель обратился к оператору до начала переписки."));
  $("conversation-log").replaceChildren(...nodes);
  $("conversation-log").scrollTop = 0;
}

function renderSummary() {
  const snapshot = selected.snapshot;
  const context = operatorContext(snapshot);
  $("summary-timing").textContent = selected.kind === "bot" ? "Чат ещё не передан оператору" : "На момент обращения · " + dateLabel(selected.created_at);
  const nodes = [];
  const reason = el("section", "summary-reason");
  reason.append(el("h3", "", selected.kind === "bot" ? "Сейчас общается ИИ" : context.needsCheck === context.question ? "Что нужно уточнить" : "Причина обращения"),
    el("p", "", selected.kind === "bot" ? "Саммари обращения будет зафиксировано, если понадобится помощь оператора." : context.question || "Причина обращения не сохранена."));
  const known = el("section", "detail-requirements");
  known.append(el("h3", "", "Что выяснил ИИ"));
  if (context.known.length) {
    const dl = el("dl");
    for (const field of context.known) dl.append(el("dt", "", field.label), el("dd", "", field.value));
    known.append(dl);
    const evidence = context.known.filter(field => field.evidence);
    if (evidence.length) {
      const details = el("details", "requirement-evidence");
      details.append(el("summary", "", "Основания из диалога"));
      for (const field of evidence) details.append(el("blockquote", "", field.evidence));
      known.append(details);
    }
  } else known.append(el("p", "", "Условия в сохранённом контексте не зафиксированы."));
  nodes.push(known);
  nodes.push(reason);
  if (selected.kind === "operator" && context.needsCheck && context.needsCheck !== context.question) {
    const missing = el("section", "summary-missing");
    missing.append(el("h3", "", "Что нужно уточнить"), el("p", "", context.needsCheck || "Отдельный перечень не сохранён. Сверьте причину обращения и диалог."));
    nodes.push(missing);
  }
  if (context.customerQuestion) {
    const question = el("details", "summary-question");
    question.append(el("summary", "", "Последний вопрос покупателя"), el("p", "", context.customerQuestion)); nodes.push(question);
  }
  if (snapshot.offers.length) {
    const offers = el("details", "summary-products");
    offers.append(el("summary", "", "Проверенные предложения · " + snapshot.offers.length));
    for (const offer of snapshot.offers) offers.append(offerCard(offer));
    nodes.push(offers);
  }
  $("request-detail").replaceChildren(...nodes);
  $("request-detail").scrollTop = 0;
}

async function loadChat(metadata, current, navigate = false) {
  clearSelection("Загружаем диалог…");
  renderLists(); controls();
  let row;
  try {
    if (metadata.kind === "bot" && !demo) {
      const history = await api.conversation(metadata.conversation_id);
      row = { ...metadata, snapshot: { ...history, offers: [], reason: "", messages: history.messages } };
    } else row = await api.detail(keyFor(metadata));
  }
  catch (error) { if (current()) clearSelection("Диалог не загружен. Проверьте номер или повторите запрос."); throw error; }
  if (!current()) return;
  let history;
  let historyFallback = false;
  try { history = metadata.kind === "bot" && !demo ? row.snapshot : await api.conversation(row.conversation_id); }
  catch (error) {
    if (["unauthorized", "credentials_required"].includes(error.code)) throw error;
    historyFallback = true;
    history = { conversation_id: row.conversation_id, messages: row.snapshot.messages };
  }
  if (!current()) return;
  selected = { ...row, kind: metadata.kind || "operator", title: metadata.title || row.title, messages: history.messages, historyFallback };
  $("operator-message").value = (!demo && replies.forConversation(selected.conversation_id)?.text) || drafts.get(selected.conversation_id) || "";
  $("reply-result").hidden = true;
  renderLists(); renderConversation(); renderSummary();
  if (navigate) { $("queue-panel").dataset.mobileView = "chat"; if (innerWidth <= 760) $("conversation-title").focus(); }
}

async function refreshChats(current, autoSelect = false) {
  const previous = selected;
  const [rows, bots] = await Promise.all([api.list(), api.listBotChats()]);
  if (!current()) return;
  requests = rows.map(row => ({ ...row, kind: "operator" })); botChats = bots;
  renderLists();
  if (previous) await loadChat(previous.kind === "bot" ? requests.find(row => row.conversation_id === previous.conversation_id) || previous : previous, current);
  else if (autoSelect && requests.length) await loadChat(requests[0], current);
}

$("login-form").addEventListener("submit", event => {
  event.preventDefault(); if (busy) return;
  const key = $("operator-key").value; $("operator-key").value = "";
  perform(async current => {
    const rows = await api.signIn(key); if (!current()) return;
    authenticated = true; requests = rows.map(row => ({ ...row, kind: "operator" }));
    botChats = await api.listBotChats(); if (!current()) return; renderLists();
    if (requests.length) await loadChat(requests[0], current);
    else if (botChats.length) await loadChat(botChats[0], current);
  });
});
$("sign-out").addEventListener("click", signOut);
$("refresh-queue").addEventListener("click", () => perform(current => refreshChats(current, true)));
$("request-number").addEventListener("input", renderLists);
$("find-form").addEventListener("submit", event => {
  event.preventDefault();
  const query = $("request-number").value.trim(); if (!query || busy) return;
  const row = [...requests, ...botChats].find(value => [keyFor(value), value.conversation_id, value.title].some(item => String(item || "").toLocaleLowerCase("ru-RU").includes(query.toLocaleLowerCase("ru-RU"))));
  perform(current => loadChat(row || { manager_request_id: query, kind: "operator" }, current, true));
});
$("show-chat-list").addEventListener("click", () => { $("queue-panel").dataset.mobileView = "list"; });
$("summary-toggle").addEventListener("click", () => { if (selected && !wide.matches) $("summary-dialog").showModal(); });
$("summary-close").addEventListener("click", () => $("summary-dialog").close());
$("operator-message").addEventListener("input", () => {
  if (selected) drafts.set(selected.conversation_id, $("operator-message").value);
  controls();
});
$("operator-message").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault(); if (!$("send-reply").disabled) $("operator-reply-form").requestSubmit();
  }
});
$("operator-reply-form").addEventListener("submit", event => {
  event.preventDefault();
  if (busy || selected?.kind !== "operator" || !$("operator-message").value.trim()) return;
  const conversationId = selected.conversation_id;
  const text = $("operator-message").value;
  const requestId = crypto.randomUUID();
  perform(async current => {
    const result = demo ? await api.reply(conversationId, text, requestId) : await replies.send(conversationId, text);
    if (!current() || selected?.conversation_id !== conversationId) return;
    if (result.delivery !== (demo ? "local_preview" : "saved") || result.conversation_id !== conversationId || result.message?.text !== text.trim()) throw new ApiError("invalid_response", "Ответ не подтверждён.");
    if (!selected.messages.some(message => message.message_id === result.message.message_id)) {
      selected.messages.push(result.message);
      $("conversation-log").append(messageElement(result.message));
    }
    $("conversation-log").scrollTop = $("conversation-log").scrollHeight;
    drafts.delete(conversationId); $("operator-message").value = "";
    $("reply-result").textContent = demo ? "Тестовый ответ добавлен в локальный предпросмотр." : "Ответ сохранён в переписке покупателя.";
    $("reply-result").hidden = false;
    // The right-hand summary remains the immutable handoff snapshot.
  });
});

async function pollChats() {
  if (demo || !authenticated || busy || polling || document.visibilityState !== "visible") return;
  const startedAt = epoch;
  const original = selected;
  const current = () => authenticated && epoch === startedAt && !busy;
  polling = true;
  try {
    const [rows, bots, history] = await Promise.all([api.list(), api.listBotChats(),
      original ? api.conversation(original.conversation_id) : Promise.resolve(null)]);
    if (!current()) return;
    requests = rows.map(row => ({ ...row, kind: "operator" })); botChats = bots;
    renderLists();
    const transferred = original?.kind === "bot" && requests.find(row => row.conversation_id === original.conversation_id);
    if (transferred && selected === original) { await loadChat(transferred, current); controls(); return; }
    if (original && selected === original && history && JSON.stringify(selected.messages) !== JSON.stringify(history.messages)) {
      const log = $("conversation-log");
      const top = log.scrollTop; const atBottom = top + log.clientHeight >= log.scrollHeight - 60;
      selected.messages = history.messages; selected.historyFallback = false;
      renderConversation(); log.scrollTop = atBottom ? log.scrollHeight : top;
    }
  } catch (error) {
    if (current()) {
      if (["unauthorized", "credentials_required"].includes(error.code)) signOut();
      $("operator-error").textContent = error.message || "Не удалось обновить переписку. Повторим обновление.";
      $("operator-error").hidden = false;
    }
  } finally { polling = false; }
}
setInterval(pollChats, 4000);
document.addEventListener("visibilitychange", pollChats);
window.addEventListener("pagehide", signOut);
controls();
if (demo) {
  $("operator-demo-banner").hidden = false;
  for (const anchor of document.querySelectorAll(".customer-chat-link,#customer-chat-link")) anchor.href = "./?demo=1";
  perform(async current => {
    const responses = await Promise.all([fetch("./fixtures/operator-chats.json"), fetch("./fixtures/catalog-offers.json")]);
    if (responses.some(response => !response.ok)) throw new Error("Не удалось загрузить тестовые диалоги.");
    const [records, offers] = await Promise.all(responses.map(response => response.json()));
    if (!current()) return;
    let storage; try { storage = sessionStorage; } catch { /* Demo can remain in memory. */ }
    api = createOperatorDemoApi({ records, offers, storage });
    authenticated = true;
    await refreshChats(current, true);
  });
}
