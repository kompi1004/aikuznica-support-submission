import { createApi } from "./lib/api.js";
import { ChatSession } from "./lib/session.js";
import { availabilityLabel, knownParams, priceLabel, safeUrl } from "./lib/presentation.js";
import { createDemoApi } from "./lib/demo.js";

const $ = id => document.getElementById(id);
const demo = new URL(location.href).searchParams.get("demo") === "1";
const config = window.SUPPORT_CONFIG || { apiBaseUrl: "" };
const mode = demo ? "demo" : "api:" + (config.apiBaseUrl || location.origin);
const memory = new Map();
const store = {
  getItem(key) { try { return (key === "pending" ? sessionStorage : localStorage).getItem(`softline-support:${mode}:${key}`); } catch { return memory.get(key) || null; } },
  setItem(key, value) { memory.set(key, value); (key === "pending" ? sessionStorage : localStorage).setItem(`softline-support:${mode}:${key}`, value); },
  removeItem(key) { memory.delete(key); (key === "pending" ? sessionStorage : localStorage).removeItem(`softline-support:${mode}:${key}`); },
};
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const link = (className, text, value) => {
  const url = safeUrl(value);
  const node = el(url ? "a" : "span", className, text);
  if (url) { node.href = url; node.target = "_blank"; node.rel = "noopener noreferrer"; }
  return node;
};

function offerCard(offer) {
  const card = el("section", "offer");
  card.dataset.offerId = String(offer.offer_id || "");
  if (typeof offer.vendor === "string") card.append(el("p", "offer-vendor", offer.vendor));
  card.append(el("h3", "", typeof offer.name === "string" ? offer.name : "Вариант покупки"));
  const params = knownParams(offer.params).filter(([key]) => ["К-во пользователей до", "Срок действия", "Тип лицензии", "Тип организации"].includes(key)).slice(0, 4);
  if (params.length) {
    const list = el("dl", "offer-params");
    for (const [key, value] of params) {
      const pair = el("div");
      pair.append(el("dt", "", key === "К-во пользователей до" ? "Пользователи" : key), el("dd", "", String(value)));
      list.append(pair);
    }
    card.append(list);
  }
  const price = priceLabel(offer);
  card.append(el("p", "offer-price" + (price.known ? "" : " price-unknown"), price.text));
  card.append(el("p", "availability", availabilityLabel(offer.availability)));
  if (safeUrl(offer.url)) card.append(link("offer-link", "Посмотреть в магазине", offer.url));
  if (typeof offer.catalog_snapshot === "string") card.append(el("p", "catalog-date", "Снимок каталога: " + offer.catalog_snapshot));
  return card;
}

function savedRequestContent(saved) {
  return [
    el("p", "saved-request", `Запрос ${saved.manager_request_id} сохранён в очереди команды.`),
    el("p", "", "Это локальное сохранение, а не передача в реальную поддержку Softline."),
  ];
}

function renderMessage(message, lastAssistant) {
  const article = el("article", "message " + (message.role === "user" ? "user" : "assistant"));
  const avatar = el("span", "avatar", message.role === "user" ? "Вы" : "s");
  avatar.setAttribute("aria-hidden", "true");
  article.append(avatar);
  const content = el("div", "message-content");
  content.append(el("p", "message-label", message.role === "user" ? "Вы" : "Помощник"), el("p", "message-text", message.text));
  if (message.pending) content.append(el("p", "pending-label", "Ответ ещё не подтверждён"));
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
      const button = el("button", "manager-button", "Сохранить запрос специалисту");
      button.type = "button";
      button.disabled = session.busy || Boolean(session.pending) || message !== lastAssistant;
      button.addEventListener("click", () => session.requestManager());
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

function render() {
  $("welcome").hidden = session.messages.length > 0 || Boolean(session.conversationId) || session.busy;
  const lastAssistant = [...session.messages].reverse().find(message => message.role === "assistant");
  $("messages").replaceChildren(...session.messages.map(message => renderMessage(message, lastAssistant)));
  const unmatchedSaved = session.managerSaved && !session.messages.some(message => message.message_id === session.managerSaved.messageId);
  $("manager-confirmation").hidden = !unmatchedSaved;
  $("manager-confirmation").replaceChildren(...(unmatchedSaved ? savedRequestContent(session.managerSaved) : []));
  $("thinking").hidden = !session.busy;
  $("thinking-text").textContent = session.pending?.kind === "manager" ? "Сохраняем запрос…" : session.errorKind === "history" && !session.pending ? "Загружаем историю…" : "Готовим ответ…";
  $("error-panel").hidden = !session.error;
  $("error-message").textContent = session.error?.message || "";
  $("retry").hidden = !session.error || (session.errorKind !== "history" && !session.error.retryable);
  $("retry").textContent = session.errorKind === "history" ? "Загрузить историю" : "Повторить запрос";
  $("retry").disabled = session.busy;
  $("edit-message").hidden = !session.error?.editable || session.pending?.kind !== "chat";
  $("message").disabled = session.busy || Boolean(session.pending);
  $("new-chat").disabled = session.busy;
  const entries = Object.entries(session.requirements || {}).filter(([, item]) => item && item.value != null);
  $("requirements").hidden = !entries.length;
  $("requirements-list").replaceChildren(...entries.flatMap(([key, item]) => [el("dt", "", { product: "Продукт", users: "Количество", updates: "Обновления" }[key] || key), el("dd", "", String(item.value))]));
  updateSend();
  const scroll = $("conversation-scroll");
  const last = $("messages").lastElementChild;
  if (!session.messages.length) scroll.scrollTop = 0;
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
const session = new ChatSession({ api, store, onChange: render });
render();
if (session.conversationId && !session.pending) session.restore();
$("message").addEventListener("input", updateSend);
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
  session.submit(text).then(() => { if (!session.pending) $("message").focus(); });
});
for (const button of document.querySelectorAll("[data-prompt]")) button.addEventListener("click", () => {
  if (session.busy || session.pending) return;
  $("message").value = button.dataset.prompt;
  $("message").focus();
  updateSend();
});
$("retry").addEventListener("click", () => session.errorKind === "history" ? session.restore() : session.retry());
$("edit-message").addEventListener("click", () => {
  const text = session.editPending();
  if (text !== null) { $("message").value = text; $("message").focus(); updateSend(); }
});
$("new-chat").addEventListener("click", () => {
  if (session.newConversation()) { $("message").value = ""; $("message").focus(); updateSend(); }
});
