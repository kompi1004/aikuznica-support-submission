// Summarize only fields already present in the immutable server snapshot.
export function operatorContext(snapshot) {
  const labels = { product: "Продукт", users: "Количество пользователей", quantity: "Количество", devices: "Количество устройств", platform: "Платформа", architecture: "Архитектура", purchase_intent: "Покупка", updates: "Обновления" };
  const brief = snapshot.operator_brief && typeof snapshot.operator_brief === "object" && !Array.isArray(snapshot.operator_brief) ? snapshot.operator_brief : {};
  const fields = new Map(Object.entries(snapshot.requirements || {}).filter(([, item]) => item && item.value != null));
  for (const [name, value] of Object.entries(brief.known_requirements || {})) if (typeof value === "string") {
    const previous = fields.get(name);
    fields.set(name, { value, evidence_quote: previous?.value === value ? previous.evidence_quote : null });
  }
  const known = [...fields].map(([name, item]) => ({
    label: Object.hasOwn(labels, name) ? labels[name] : name,
    value: typeof item.value === "object" ? JSON.stringify(item.value) : String(item.value),
    evidence: typeof item.evidence_quote === "string" ? item.evidence_quote : null,
  }));
  const last = [...(snapshot.messages || [])].reverse().find(message => message.role === "assistant");
  const customer = [...(snapshot.messages || [])].reverse().find(message => message.role === "user");
  const explicitQuestion = typeof brief.question_for_operator === "string" && brief.question_for_operator.trim() ? brief.question_for_operator : null;
  return {
    known,
    needsCheck: explicitQuestion || (typeof last?.manager_reason === "string" && last.manager_reason.trim() ? last.manager_reason : null),
    question: explicitQuestion || snapshot.reason,
    customerQuestion: Object.hasOwn(brief, "customer_question") ? (typeof brief.customer_question === "string" ? brief.customer_question : null) : customer?.text || null,
  };
}
