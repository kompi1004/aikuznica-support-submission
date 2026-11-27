import { ApiError } from "./api.js";

// This scripted transport is enabled only by the explicit ?demo=1 URL.
export function createDemoApi({ offers, storage, makeId = () => crypto.randomUUID(), delayMs = 450 }) {
  let db;
  try { db = JSON.parse(storage.getItem("softline-support:demo-db") || "null"); } catch { /* Invalid demo cache is ignored. */ }
  if (!db || !db.conversations || !db.responses || !db.managerResponses) db = { conversations: {}, responses: {}, managerResponses: {} };
  const save = () => { try { storage.setItem("softline-support:demo-db", JSON.stringify(db)); } catch { /* Demo still works in memory. */ } };
  const delay = () => new Promise(resolve => setTimeout(resolve, delayMs));
  return {
    async sendChat(body) {
      await delay();
      const cached = db.responses[body.request_id];
      if (cached) {
        if (cached.body !== JSON.stringify(body)) throw new ApiError("request_conflict", "Содержание тестового запроса изменилось.", { editable: true });
        return cached.reply;
      }
      const conversationId = body.conversation_id || "demo-" + makeId();
      if (body.conversation_id && !db.conversations[conversationId]) throw new ApiError("conversation_not_found", "Тестовый диалог не найден.");
      const conversation = db.conversations[conversationId] || { messages: [], requirements: {} };
      const text = body.message.toLowerCase();
      const requirements = { ...conversation.requirements };
      let answer = "Какие задачи должна решать программа и на какой операционной системе вы планируете работать?";
      let status = "clarify";
      let selected = [];
      let managerReason = null;
      if (/mdaemon/i.test(body.message)) requirements.product = { value: "MDaemon Messaging Server", evidence_quote: body.message };
      else if (/angie/i.test(text)) {
        requirements.product = { value: "Angie PRO", evidence_quote: body.message };
        delete requirements.users;
      } else if (/pdf/.test(text)) {
        delete requirements.product;
        delete requirements.users;
        delete requirements.updates;
      }
      if (/год/.test(text)) requirements.updates = { value: "Обновления на год", evidence_quote: body.message };
      const count = /\b10\b/.test(text) ? "10" : /\b5\b/.test(text) ? "5" : null;
      if (requirements.product?.value === "MDaemon Messaging Server") {
        answer = "На сколько пользователей нужна лицензия? Уточните также срок обновлений, если он ещё не указан.";
        if (count && requirements.updates) {
          requirements.users = { value: count + " пользователей", evidence_quote: body.message };
          selected = [offers[count === "10" ? "19575" : "19574"]];
          answer = `В проверочном снимке есть вариант MDaemon на ${count} пользователей с обновлениями на год. Срок обновлений не определяет сам по себе срок права использования. Условия покупки нужно подтвердить.`;
          status = "recommendation";
        }
      } else if (/angie/i.test(text)) {
        selected = [offers["424574"]];
        answer = "Цена этого варианта в исходном каталоге не подтверждена. Можно сохранить запрос для уточнения цены и условий.";
        status = "manager_required";
        managerReason = "Уточнить цену Angie PRO на год для одной инсталляции";
      } else if (/pdf/.test(text)) {
        answer = "Что нужно делать с PDF: читать, редактировать, преобразовывать в другой формат или распознавать сканы? Какая у вас операционная система?";
      }
      const reply = {
        conversation_id: conversationId, message_id: "demo-message-" + makeId(), text: answer, status,
        offers: selected,
        sources: selected.map(offer => ({ source_id: `catalog:${offer.catalog_snapshot}:${offer.offer_id}`, title: "Каталог Store · " + offer.name, url: offer.url, service: "Store" })),
        requirements, manager_reason: managerReason,
      };
      conversation.messages.push({ role: "user", text: body.message, message_id: "demo-user-" + body.request_id, offers: [], sources: [] }, { ...reply, role: "assistant" });
      conversation.requirements = requirements;
      db.conversations[conversationId] = conversation;
      db.responses[body.request_id] = { body: JSON.stringify(body), reply };
      save();
      return reply;
    },
    async restoreConversation(conversationId) {
      await delay();
      const history = db.conversations[conversationId];
      if (!history) throw new ApiError("conversation_not_found", "Тестовый диалог больше не доступен.");
      return { conversation_id: conversationId, ...history };
    },
    async saveManagerRequest(body) {
      await delay();
      const cached = db.managerResponses[body.request_id];
      if (cached && cached.body !== JSON.stringify(body)) throw new ApiError("request_conflict", "Содержание тестового запроса изменилось.");
      if (cached) return cached.reply;
      if (body.conversation_id && !db.conversations[body.conversation_id]) throw new ApiError("conversation_not_found", "Тестовый диалог не найден.");
      const conversationId = body.conversation_id || "demo-" + makeId();
      db.conversations[conversationId] ||= { messages: [], requirements: {} };
      const reply = { status: "saved", manager_request_id: "demo-request-" + makeId(), conversation_id: conversationId };
      db.managerResponses[body.request_id] = { body: JSON.stringify(body), reply };
      save();
      return reply;
    },
  };
}
