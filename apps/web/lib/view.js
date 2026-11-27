import { availabilityLabel, knownParams, priceLabel, safeUrl } from "./presentation.js";

export const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

export const link = (className, text, value) => {
  const url = safeUrl(value);
  const node = el(url ? "a" : "span", className, text);
  if (url) { node.href = url; node.target = "_blank"; node.rel = "noopener noreferrer"; }
  return node;
};

export function offerCard(offer) {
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
