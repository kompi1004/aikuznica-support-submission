// Summarize only fields already present in the immutable server snapshot.
export function operatorContext(snapshot) {
  const labels = { product: "Продукт", users: "Количество пользователей", quantity: "Количество", devices: "Устройства", platform: "Платформа", updates: "Обновления" };
  const known = Object.entries(snapshot.requirements || {}).filter(([, item]) => item && item.value != null).map(([name, item]) => ({
    label: labels[name] || name,
    value: typeof item.value === "object" ? JSON.stringify(item.value) : String(item.value),
    evidence: typeof item.evidence_quote === "string" ? item.evidence_quote : null,
  }));
  const last = [...(snapshot.messages || [])].reverse().find(message => message.role === "assistant");
  return {
    known,
    needsCheck: typeof last?.manager_reason === "string" && last.manager_reason.trim() ? last.manager_reason : null,
    question: snapshot.reason,
  };
}
