import { createOperatorApi } from "./lib/operator-api.js";
import { el, link, offerCard } from "./lib/view.js";
import { operatorContext } from "./lib/operator-context.js";

const $ = id => document.getElementById(id);
const api = createOperatorApi({ baseUrl: window.SUPPORT_CONFIG?.apiBaseUrl || "" });
let authenticated = false;
let busy = false;
let selectedId = null;

function controls() {
  for (const id of ["sign-in", "refresh-queue", "find-request"]) $(id).disabled = busy;
  $("operator-loading").hidden = !busy;
  $("login-panel").hidden = authenticated;
  $("queue-panel").hidden = !authenticated;
  $("sign-out").hidden = !authenticated;
  for (const button of $("request-list").querySelectorAll("button")) button.disabled = busy;
}

function clearData() {
  selectedId = null;
  $("request-list").replaceChildren();
  $("request-detail").replaceChildren(el("p", "detail-placeholder", "Выберите заявку, чтобы увидеть сохранённый контекст."));
  $("request-number").value = "";
  $("queue-count").textContent = "";
}

async function perform(action) {
  if (busy) return;
  busy = true;
  $("operator-error").hidden = true;
  controls();
  try { await action(); }
  catch (error) {
    if (["unauthorized", "credentials_required"].includes(error.code)) {
      api.signOut(); authenticated = false; clearData();
    }
    $("operator-error").textContent = error.message || "Не удалось загрузить очередь.";
    $("operator-error").hidden = false;
  } finally { busy = false; controls(); }
}

const dateLabel = value => new Intl.DateTimeFormat("ru-RU", { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
const statusLabel = value => value === "saved" ? "Сохранена" : "Статус: " + value;

function renderList(rows) {
  $("queue-empty").hidden = rows.length !== 0;
  $("queue-count").textContent = rows.length === 100 ? "Последние 100 заявок. Другую заявку можно найти по номеру." : `Заявок: ${rows.length}`;
  $("request-list").replaceChildren(...rows.map(row => {
    const item = el("li");
    const button = el("button", "queue-item");
    button.type = "button"; button.dataset.requestId = row.manager_request_id;
    button.setAttribute("aria-pressed", String(row.manager_request_id === selectedId));
    button.append(el("strong", "queue-number", row.manager_request_id), el("span", "queue-reason", row.reason), el("span", "queue-meta", dateLabel(row.created_at) + " · " + statusLabel(row.status)));
    button.addEventListener("click", () => openRequest(row.manager_request_id));
    item.append(button); return item;
  }));
}

function renderDetail(row) {
  const snapshot = row.snapshot;
  const context = operatorContext(snapshot);
  const heading = el("div", "detail-heading");
  heading.append(el("p", "eyebrow", statusLabel(row.status) + " · " + dateLabel(row.created_at)), el("h2", "", "Заявка " + row.manager_request_id), el("p", "snapshot-note", "Сохранённый контекст на момент отправки заявки"));
  const reason = el("section", "detail-reason");
  reason.append(el("h3", "", "Вопрос специалисту / причина обращения"), el("p", "message-text", context.question));
  if (context.question !== snapshot.reason) reason.append(el("p", "", "Причина обращения: " + snapshot.reason));
  if (context.customerQuestion) reason.append(el("h3", "", "Последний вопрос клиента"), el("p", "message-text", context.customerQuestion));
  const requirements = el("section", "detail-requirements");
  requirements.append(el("h3", "", "Что известно"));
  if (context.known.length) {
    const list = el("dl");
    for (const item of context.known) {
      list.append(el("dt", "", item.label), el("dd", "", item.value));
      if (item.evidence) list.append(el("dd", "requirement-evidence", "Основание: «" + item.evidence + "»"));
    }
    requirements.append(list);
  } else requirements.append(el("p", "", "Требования в снимке не зафиксированы."));
  const missing = el("section", "detail-missing");
  missing.append(el("h3", "", "Что нужно проверить"), el("p", "message-text", context.needsCheck || "Недостающие сведения отдельно не перечислены в снимке. Сверьте вопрос специалисту и историю диалога."));
  const products = el("section", "detail-products");
  products.append(el("h3", "", "Проверенные предложения"));
  if (snapshot.offers.length) for (const offer of snapshot.offers) products.append(offerCard(offer));
  else products.append(el("p", "", "Предложений в заявке нет."));
  const history = el("section", "detail-history");
  history.append(el("h3", "", "История диалога"));
  if (!snapshot.messages.length) history.append(el("p", "", "Заявка отправлена до начала переписки."));
  for (const message of snapshot.messages) {
    const item = el("article", "operator-message " + message.role);
    item.append(el("p", "message-label", message.role === "user" ? "Клиент" : "Помощник"), el("p", "message-text", message.text));
    for (const source of Array.isArray(message.sources) ? message.sources : []) if (source && typeof source === "object") item.append(link("source-link", source.title || source.service || "Источник", source.url));
    history.append(item);
  }
  $("request-detail").replaceChildren(heading, requirements, missing, reason, products, history, el("p", "detail-conversation", "Диалог: " + snapshot.conversation_id));
}

function openRequest(id) {
  return perform(async () => {
    // Clear the previous card before loading another number, including failed lookups.
    $("request-detail").replaceChildren(el("p", "detail-placeholder", "Загружаем снимок заявки…"));
    selectedId = null;
    for (const button of $("request-list").querySelectorAll("button")) button.setAttribute("aria-pressed", "false");
    let row;
    try { row = await api.detail(id); }
    catch (error) { $("request-detail").replaceChildren(el("p", "detail-placeholder", "Снимок не загружен. Проверьте номер или повторите запрос.")); throw error; }
    selectedId = row.manager_request_id;
    renderDetail(row);
    for (const button of $("request-list").querySelectorAll("button")) button.setAttribute("aria-pressed", String(button.dataset.requestId === selectedId));
  });
}

$("login-form").addEventListener("submit", event => {
  event.preventDefault();
  if (busy) return;
  const key = $("operator-key").value;
  $("operator-key").value = "";
  perform(async () => { const rows = await api.signIn(key); authenticated = true; renderList(rows); });
});
$("sign-out").addEventListener("click", () => { api.signOut(); authenticated = false; clearData(); controls(); });
$("refresh-queue").addEventListener("click", () => perform(async () => renderList(await api.list())));
$("find-form").addEventListener("submit", event => { event.preventDefault(); openRequest($("request-number").value.trim()); });
window.addEventListener("pagehide", () => { api.signOut(); authenticated = false; clearData(); $("operator-key").value = ""; controls(); });
controls();
