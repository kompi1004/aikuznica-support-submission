export function safeUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

export function priceLabel(offer) {
  const raw = typeof offer.price === "string" ? offer.price : "";
  if (!/^\d+(?:\.\d{1,2})?$/.test(raw) || !/[1-9]/.test(raw)) return { text: "Цена уточняется", known: false };
  const [integer, fraction = ""] = raw.split(".");
  const grouped = integer.replace(/^0+(?=\d)/, "").replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0");
  const currency = { RUR: "₽", RUB: "₽", USD: "$", EUR: "€" }[offer.currency] || (offer.currency || "валюта не указана");
  return { text: `${grouped},${fraction.padEnd(2, "0")}\u00a0${currency}`, known: true };
}

export function availabilityLabel(value) {
  return value === true ? "Доступность указана в каталоге. Условия поставки нужно подтвердить." : "Доступность покупки не подтверждена";
}

export function knownParams(params = {}) {
  if (!params || typeof params !== "object" || Array.isArray(params)) return [];
  return Object.entries(params).filter(([, value]) => ["string", "number", "boolean"].includes(typeof value) &&
    !["", "другое или отсутствует", "не определено"].includes(String(value).trim().toLowerCase()));
}
