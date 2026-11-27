"""Extract this article's structured text, headings and FAQs from public data."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urljoin

from prepare_corpus import Document, Node, SKIP, canonical_url, nodes
from nuxt_payload import read_nuxt_data


def normalized(text):
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Sections:
    title: str
    url: str
    references: dict = field(default_factory=dict)
    sections: list = field(default_factory=list)
    path: list = field(default_factory=list)
    anchor: str | None = None
    images: int = 0
    faqs: int = 0
    excluded_components: list = field(default_factory=list)
    gaps: list = field(default_factory=list)
    unresolved_links: set = field(default_factory=set)

    def heading(self, title, level=2, anchor=None):
        title = normalized(str(title or ""))
        if not title or (level == 1 and title == self.title):
            return
        while self.path and self.path[-1][0] >= level:
            self.path.pop()
        self.path.append((level, title))
        self.anchor = anchor or None

    def add(self, text):
        text = text.strip()
        if not text:
            return
        path = [name for _, name in self.path]
        if not self.sections or self.sections[-1]["path"] != path or self.sections[-1]["anchor"] != self.anchor:
            self.sections.append({"path": path, "anchor": self.anchor, "paragraphs": []})
        paragraphs = self.sections[-1]["paragraphs"]
        if not paragraphs or paragraphs[-1] != text:
            paragraphs.append(text)

    def inline(self, node):
        if isinstance(node, str):
            return node
        if node.tag in SKIP or "hidden" in node.attrs or node.attrs.get("aria-hidden") == "true":
            return ""
        if node.tag == "img":
            self.images += 1
            return node.attrs.get("alt", "")
        if node.tag == "br":
            return "\n"
        text = "".join(self.inline(child) for child in node.children)
        if node.tag in {"p", "div", "li", "ul", "ol", "pre"}:
            return "\n" + text + "\n"
        if node.tag == "a":
            href = node.attrs.get("href", "") or ""
            if href.startswith("collection://articles/"):
                reference, marker, fragment = href.removeprefix("collection://articles/").partition("#")
                slug = self.references.get(reference)
                if slug:
                    href = "https://docs.softline.com/ru-ru/" + slug + (marker + fragment if marker else "")
                else:
                    self.unresolved_links.add(href)
                    href = ""
            if href.startswith(("javascript:", "data:")):
                href = ""
            if href:
                target = urljoin(self.url, href)
                if normalized(text) != target:
                    return f"{text} ({target})"
        return text

    def html(self, html):
        root = Document(str(html or "")).root
        self.walk(root)

    def walk(self, node):
        if isinstance(node, str):
            if normalized(node):
                self.add(normalized(node))
            return
        classes = node.attrs.get("class", "").lower()
        if node.tag in SKIP or "hidden" in node.attrs or node.attrs.get("aria-hidden") == "true" or any(key in classes for key in ("breadcrumbs", "cookie", "feedback", "article-rating")):
            return
        if node.tag in {"ul", "ol"}:
            anchors = [item for item in nodes(node) if item.tag == "a"]
            if len(anchors) > 1 and all((item.attrs.get("href") or "").startswith("#") for item in anchors):
                self.excluded_components.append("table_of_contents")
                return
        if re.fullmatch("h[1-6]", node.tag):
            self.heading(self.inline(node), int(node.tag[1]), node.attrs.get("id") or node.attrs.get("data-hash"))
            return
        if node.tag == "table":
            rows = []
            for row in nodes(node):
                if row.tag == "tr":
                    cells = [normalized(self.inline(cell)) for cell in row.children if isinstance(cell, Node) and cell.tag in {"td", "th"}]
                    if any(cells):
                        rows.append(" | ".join(cells))
            self.add("\n".join(rows))
            return
        if node.tag in {"p", "li", "pre", "blockquote"}:
            text = self.inline(node)
            text = "\n".join(normalized(line) for line in text.splitlines() if normalized(line))
            self.add(("• " if node.tag == "li" else "") + text)
            return
        if node.tag == "img":
            self.images += 1
            return
        for child in node.children:
            self.walk(child)

    def blocks(self, blocks):
        if not isinstance(blocks, list):
            self.gaps.append("invalid_content_blocks")
            return
        for block in blocks:
            if not isinstance(block, dict):
                self.gaps.append("invalid_content_block")
                continue
            component, cfg = block.get("component"), block.get("settings") or {}
            if not isinstance(cfg, dict):
                self.gaps.append("invalid_component_settings")
                continue
            if component in {"commonBlock", "quoteBlock", "textBlock", "htmlBlock"}:
                self.heading(cfg.get("title"), _level(cfg.get("heading"), 2), cfg.get("anchor"))
                self.html(cfg.get("text") or cfg.get("body") or cfg.get("html"))
            elif component == "repeatedBlock":
                for item in cfg.get("blocks", []):
                    value = item.get("value", {})
                    self.heading(value.get("title"), _level(value.get("heading"), 3), value.get("anchor"))
                    self.html(value.get("body") or value.get("text"))
                    self.faqs += int(bool(cfg.get("collapsable")))
            elif component == "sectionColumnsBlock":
                for column in cfg.get("columns", []):
                    self.blocks(column.get("children", []))
            elif component == "sectionContentBlock":
                for item in cfg.get("content", []):
                    field = item.get("field", {})
                    name, value = field.get("name"), item.get("value")
                    if name in {"title", "subtitle"} and field.get("type") == "text":
                        self.heading(value, 2 if name == "title" else 3)
                    elif name == "text" and field.get("type") == "html":
                        self.html(value)
                    elif name == "linksblocks":
                        self.excluded_components.append("article_navigation_links")
                    else:
                        self.gaps.append("unsupported_content_field:" + str(name))
            elif component == "apiTableBlock":
                for item in cfg.get("table", []):
                    name, value = item.get("field", {}).get("name"), item.get("value") or {}
                    if name == "heading":
                        self.heading(value.get("title"), _level(value.get("heading"), 3), value.get("hash"))
                    elif name == "attr":
                        self.add(" | ".join(str(value[key]) for key in ("name", "parent", "type", "required") if value.get(key)))
                        self.html(value.get("description"))
                    else:
                        self.gaps.append("unsupported_api_table_field:" + str(name))
            elif component in {"screenshotBlock", "imageBlock"}:
                self.images += 1
                self.html(cfg.get("caption"))
            elif component == "codeBlock":
                self.heading(cfg.get("title"), _level(cfg.get("heading"), 3), cfg.get("anchor"))
                self.add(str(cfg.get("code") or cfg.get("text") or ""))
            elif component == "fileBlock":
                self.html(cfg.get("caption"))
                if cfg.get("url"):
                    self.add(urljoin(self.url, str(cfg["url"])))
                self.excluded_components.append("linked_file_body_not_fetched")
            elif component in {"sectionLinksBlock", "bannersBlock"}:
                self.excluded_components.append(str(component))
            elif component in {"dividerBlock", "spacerBlock", "formBlock", "videoBlock"}:
                self.excluded_components.append(str(component))
                self.html(cfg.get("caption"))
            else:
                self.gaps.append("unsupported_component:" + str(component))


def _level(value, default):
    return int(value[1]) if isinstance(value, str) and re.fullmatch("h[1-6]", value) else default


def decoded_page(html, payload_cache=None):
    document = Document(html.decode("utf-8-sig"))
    for node in nodes(document.root):
        if node.tag == "script":
            source = "".join(item for item in node.children if isinstance(item, str)).strip()
            if source.startswith("window.__NUXT__="):
                cache_file = None
                if payload_cache is not None:
                    key = hashlib.sha256(html).hexdigest()
                    cache_file = Path(payload_cache) / (key + ".json")
                    if cache_file.exists():
                        cached = json.loads(cache_file.read_text(encoding="utf-8"))
                        encoded = json.dumps(cached["data"], ensure_ascii=False, sort_keys=True).encode("utf-8")
                        if cached.get("raw_sha256") == key and cached.get("data_sha256") == hashlib.sha256(encoded).hexdigest():
                            return document, cached["data"]
                data = read_nuxt_data(source)
                if cache_file is not None:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
                    cache_file.write_text(json.dumps({"raw_sha256": key, "data_sha256": hashlib.sha256(encoded).hexdigest(), "data": data}, ensure_ascii=False), encoding="utf-8", newline="\n")
                return document, data
    return document, None


def public_articles(data):
    result = {}
    cache = (data or {}).get("apollo", {}).get("defaultClient", {})
    for key, record in cache.items():
        if not key.startswith("ROOT_QUERY.articlesCollection(") or not isinstance(record, dict):
            continue
        arguments = key.split("(", 1)[1].split(")", 1)[0]
        try:
            query = json.loads(arguments)
        except ValueError:
            continue
        if query.get("filter") != {"published": True} or query.get("lang") != "ru-ru" or query.get("populate") != 0:
            continue
        if isinstance(record.get("slug"), str) and record.get("_id"):
            result[record["_id"]] = record["slug"]
    return result


def extract_article(url, body, payload_cache=None):
    document, data = decoded_page(body, payload_cache)
    registry = public_articles(data)
    if url.startswith("https://docs.softline.com/"):
        slug = url.removeprefix("https://docs.softline.com/ru-ru/")
        cache = (data or {}).get("apollo", {}).get("defaultClient", {})
        candidates = [record for record in cache.values() if isinstance(record, dict) and record.get("slug") == slug and "content" in record]
        if not candidates:
            return None, registry, {"state": "index_or_missing_article"}
        if len(candidates) != 1:
            raise ValueError("ambiguous_article_payload")
        record = candidates[0]
        title = record.get("heading") or record.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("missing_article_title")
        output = Sections(normalized(title), url, registry)
        content = record.get("content")
        if isinstance(content, dict) and content.get("type") == "json":
            output.blocks(content.get("json") or [])
        elif isinstance(content, str):
            output.html(content)
        elif content:
            output.gaps.append("unsupported_content_type")
        return output, registry, {"state": "article", "method": "static_nuxt_data_ast", "publisher_group": bool(record.get("group"))}
    candidates = [node for node in nodes(document.root) if "b-page-content__column_left" in node.attrs.get("class", "").split()]
    if len(candidates) != 1:
        raise ValueError("unexpected_store_article_structure")
    headings = [node for node in nodes(candidates[0]) if node.tag == "h1"]
    if len(headings) != 1:
        raise ValueError("ambiguous_store_title")
    reader = Sections("", url)
    reader.title = normalized(reader.inline(headings[0]))
    reader.walk(candidates[0])
    return reader, {}, {"state": "article", "method": "article_dom"}
