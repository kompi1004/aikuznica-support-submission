import { createApi } from "./lib/api.js";
import { ChatWorkspace } from "./lib/chat-workspace.js";
import { el, link, offerCard } from "./lib/view.js";
import { createDemoApi } from "./lib/demo.js";

const $ = id => document.getElementById(id);
let session;
let renderedChatId = null;
let operatorMessageId = null;
const demo = new URL(location.href).searchParams.get("demo") === "1";
const config = window.SUPPORT_CONFIG || { apiBaseUrl: "" };
const mode = demo ? "demo" : "api:" + (config.apiBaseUrl || location.origin);
const memory = new Map();
function scopedStore(prefix, legacy = false) {
  const storageFor = key => key === "pending" || key === "draft" || (demo && !legacy) ? sessionStorage : localStorage;
  const fullKey = key => prefix + ":" + key;
  return {
    getItem(key) { const full = fullKey(key); if (memory.has(full)) return memory.get(full); try { return storageFor(key).getItem(full); } catch { return null; } },
    setItem(key, value) { const full = fullKey(key); memory.set(full, value); storageFor(key).setItem(full, value); },
    removeItem(key) { const full = fullKey(key); memory.set(full, null); storageFor(key).removeItem(full); },
  };
}
const legacyStore = scopedStore(`softline-support:${mode}`, true);
const indexStore = scopedStore(`softline-support:${mode}:workspace`);
const sessionStore = id => scopedStore(`softline-support:${mode}:chat:${id}`);

const mobileHistory = matchMedia("(max-width:760px)");
function positionHistory() {
  if (mobileHistory.matches) $("chat-history-mobile-slot").append($("chat-history"));
  else {
    if ($("chat-history-dialog").open) $("chat-history-dialog").close();
    $("requirements").before($("chat-history"));
  }
}
positionHistory();
mobileHistory.addEventListener("change", positionHistory);

function renderChatList() {
  $("conversation-list").replaceChildren(...workspace.cards.map(chat => {
    const li = el("li");
    const button = el("button", "conversation-card");
    button.type = "button"; button.dataset.chatId = chat.id;
    button.setAttribute("aria-pressed", String(chat.id === workspace.activeId));
    button.append(el("strong", "conversation-card-title", chat.title), el("span", "conversation-card-preview", chat.preview || "Пока нет сообщений"));
    const state = { busy: chat.mode === "operator" ? "Сохраняем сообщение…" : "Готовим ответ…", pending: "Ответ не подтверждён · можно повторить", saved: "Обращение сохранено", error: "История временно недоступна" }[chat.state];
    if (state) button.append(el("span", "conversation-card-state" + (chat.state === "pending" ? " needs-attention" : ""), state));
    button.addEventListener("click", async () => {
      if (await workspace.activateChat(chat.id) && workspace.activeId === chat.id) {
        if ($("chat-history-dialog").open) $("chat-history-dialog").close();
        $("message").focus();
      }
    });
    li.append(button); return li;
  }));
}
function savedRequestContent(saved) {
  return [
    el("p", "saved-request", `Запрос ${saved.manager_request_id} сохранён в очереди команды.`),
    el("p", "", "Это локальное сохранение, а не передача в реальную поддержку Softline."),
  ];
}

function renderMessage(message, lastAssistant) {
  const article = el("article", "message " + (message.role === "user" ? "user" : "assistant"));
  const avatar = el("span", "avatar", message.role === "user" ? "Вы" : message.role === "operator" ? "ОП" : "ИИ");
  avatar.setAttribute("aria-hidden", "true");
  article.append(avatar);
  const content = el("div", "message-content");
  content.append(el("p", "message-label", message.role === "user" ? "Вы" : message.role === "operator" ? "Оператор" : "Помощник"), el("p", "message-text", message.text));
  if (message.pending) content.append(el("p", "pending-label", session.mode === "operator" ? "Сохранение сообщения ещё не подтверждено" : "Ответ ещё не подтверждён"));
  if (Array.isArray(message.offers) && message.offers.length) {
    const offers = el("div", "offers");
    for (const offer of message.offers.filter(value => value && typeof value === "object")) offers.append(offerCard(offer));
    content.append(offers);
  }
  if (Array.isArray(message.sources) && message.sources.length) {
    const sources = el("div", "sources");
    sources.append(el("p", "sources-title", "Источники ответа"));
    for (const source of message.sources.filter(value => value && typeof value === "object")) sources.append(link("source-link", source.title || source.service || "Источник", source.url));
    content.append(sources);
  }
  const saved = message.manager_saved || (session.managerSaved?.messageId === message.message_id ? session.managerSaved : null);
  if (message.status === "manager_required" || saved) {
    const panel = el("div", "manager-panel");
    if (saved) {
      panel.append(...savedRequestContent(saved));
    } else {
      panel.append(el("p", "", "Можно сохранить запрос с историей диалога для уточнения условий. Он останется в очереди команды."));
      const button = el("button", "manager-button", "Обратиться к оператору");
      button.type = "button";
      button.disabled = session.busy || Boolean(session.pending) || message !== lastAssistant;
      button.addEventListener("click", () => openOperator(message.manager_reason || "", message.message_id));
      panel.append(button);
    }
    content.append(panel);
  }
  article.append(content);
  return article;
}

function updateSend() {
  $("send").disabled = session.busy || Boolean(session.pending) || !$("message").value.trim();
}

function render(_workspace, changedChatId, options = {}) {
  if (changedChatId && changedChatId !== workspace.activeId) {
    renderChatList();
    return;
  }
  const scroll = $("conversation-scroll");
  const previousTop = scroll.scrollTop;
  const wasAtBottom = scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 60;
  session = workspace.session;
  if (renderedChatId !== workspace.activeId) {
    renderedChatId = workspace.activeId;
    $("message").value = workspace.getDraft();
    operatorMessageId = null;
    $("operator-reason").value = "";
  }
  renderChatList();
  $("welcome").hidden = session.messages.length > 0 || Boolean(session.conversationId) || session.busy;
  const lastAssistant = [...session.messages].reverse().find(message => message.role === "assistant");
  $("messages").replaceChildren(...session.messages.map(message => renderMessage(message, lastAssistant)));
  const unmatchedSaved = session.managerSaved && !session.messages.some(message => message.message_id === session.managerSaved.messageId);
  $("manager-confirmation").hidden = !unmatchedSaved;
  $("manager-confirmation").replaceChildren(...(unmatchedSaved ? savedRequestContent(session.managerSaved) : []));
  $("thinking").hidden = !session.busy;
  $("thinking-text").textContent = session.pending?.kind === "manager" ? "Сохраняем запрос…" : session.errorKind === "history" && !session.pending ? "Загружаем историю…" : session.mode === "operator" ? "Сохраняем сообщение…" : "Готовим ответ…";
  $("conversation-mode").hidden = session.mode !== "operator" && !session.syncError;
  $("conversation-mode").textContent = session.syncError || "Диалог передан оператору. Новые сообщения сохраняются для команды; ответы появятся здесь.";
  $("error-panel").hidden = !session.error;
  $("error-message").textContent = session.error?.message || "";
  $("retry").hidden = !session.error || (session.errorKind !== "history" && !session.error.retryable);
  $("retry").textContent = session.errorKind === "history" ? "Загрузить историю" : "Повторить запрос";
  $("retry").disabled = session.busy;
  $("edit-message").hidden = !session.error?.editable || session.pending?.kind !== "chat";
  $("message").disabled = session.busy || Boolean(session.pending);
  const managerPending = session.pending?.kind === "manager";
  $("operator-reason").disabled = session.busy || managerPending;
  $("operator-submit").disabled = session.busy || Boolean(session.pending);
  $("operator-form-retry").hidden = !managerPending || !session.error?.retryable;
  $("operator-form-retry").disabled = session.busy;
  $("operator-form-error").hidden = session.errorKind !== "manager" || !session.error;
  $("operator-form-error").textContent = session.errorKind === "manager" ? session.error?.message || "" : "";
  const entries = Object.entries(session.requirements || {}).filter(([, item]) => item && item.value != null);
  $("requirements").hidden = !entries.length;
  $("requirements-list").replaceChildren(...entries.flatMap(([key, item]) => [el("dt", "", { product: "Продукт", users: "Количество", updates: "Обновления" }[key] || key), el("dd", "", String(item.value))]));
  updateSend();
  const last = $("messages").lastElementChild;
  if (options.quiet && !wasAtBottom) scroll.scrollTop = previousTop;
  else if (!session.messages.length) scroll.scrollTop = 0;
  else if (last && last.offsetHeight > scroll.clientHeight - 30 && !last.querySelector(".saved-request")) {
    scroll.scrollTop += last.getBoundingClientRect().top - scroll.getBoundingClientRect().top - 18;
  } else scroll.scrollTop = scroll.scrollHeight;
}

let api;
if (demo) {
  $("demo-banner").hidden = false;
  const response = await fetch("./fixtures/catalog-offers.json");
  api = createDemoApi({ offers: await response.json(), storage: sessionStorage });
} else {
  api = createApi({ baseUrl: config.apiBaseUrl });
}
const workspace = new ChatWorkspace({ api, indexStore, sessionStore, legacyStore, onChange: render });
session = workspace.session;
render();
workspace.restoreActive();
$("message").addEventListener("input", () => { workspace.setDraft($("message").value); updateSend(); });
$("message").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!$("send").disabled) $("chat-form").requestSubmit();
  }
});
$("chat-form").addEventListener("submit", event => {
  event.preventDefault();
  if (session.busy || session.pending || !$("message").value.trim()) return;
  const text = $("message").value;
  $("message").value = "";
  workspace.setDraft("");
  const active = session;
  active.submit(text).then(() => { if (workspace.session === active && !active.pending) $("message").focus(); });
});
for (const button of document.querySelectorAll("[data-prompt]")) button.addEventListener("click", () => {
  if (session.busy || session.pending) return;
  $("message").value = button.dataset.prompt;
  workspace.setDraft($("message").value);
  $("message").focus();
  updateSend();
});
$("retry").addEventListener("click", () => session.errorKind === "history" ? session.restore() : session.retry());
$("edit-message").addEventListener("click", () => {
  const text = session.editPending();
  if (text !== null) { $("message").value = text; workspace.setDraft(text); $("message").focus(); updateSend(); }
});
function newChat() {
  if (workspace.createChat()) {
    if ($("chat-history-dialog").open) $("chat-history-dialog").close();
    $("message").focus(); updateSend();
  }
}
$("new-chat").addEventListener("click", newChat);
$("new-chat-from-history").addEventListener("click", newChat);
$("chat-history-toggle").addEventListener("click", () => $("chat-history-dialog").showModal());
$("chat-history-close").addEventListener("click", () => $("chat-history-dialog").close());

function openOperator(reason = "", messageId = null) {
  operatorMessageId = messageId;
  $("operator-reason").value = session.pending?.kind === "manager" ? session.pending.body.reason : reason;
  render();
  $("operator-dialog").showModal();
}
$("contact-operator").addEventListener("click", () => openOperator());
$("operator-cancel").addEventListener("click", () => $("operator-dialog").close());
$("operator-form").addEventListener("submit", async event => {
  event.preventDefault();
  const active = session;
  const sent = await active.requestOperator($("operator-reason").value, { messageId: operatorMessageId });
  if (workspace.session === active && sent && !active.pending) $("operator-dialog").close();
});
$("operator-form-retry").addEventListener("click", async () => {
  const active = session;
  await active.retry();
  if (workspace.session === active && !active.pending) $("operator-dialog").close();
});

if (!demo) {
  const refreshHistory = () => {
    if (document.visibilityState === "visible") workspace.session.restore({ quiet: true });
  };
  setInterval(refreshHistory, 4000);
  document.addEventListener("visibilitychange", refreshHistory);
}
