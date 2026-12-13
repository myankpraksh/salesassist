"""The knowledge base: policies, FAQs, guides and spec sheets the shopper agent can search.

Collection `kb_docs/{id}`. Every write needs the role manager and is audited. Each document
is also pushed to the Gemini Enterprise (Discovery Engine) data store named by the env
KNOWLEDGE_DATA_STORE (projects/P/locations/L/collections/default_collection/dataStores/NAME)
through the Documents REST API. A failed sync never loses the document: the error is stored
in `index_error` and `index_status` becomes "error". Without KNOWLEDGE_DATA_STORE (local runs,
tests) nothing is pushed, status stays "pending" and `search` is a keyword search.

The three functions that touch the network are module level (`_remote_upsert`,
`_remote_delete`, `_remote_list_ids`) so tests can replace them.
"""

import asyncio
import base64
import functools
import html
import json
import logging
import os
import re
from html.parser import HTMLParser
from pathlib import Path

from app.store.docstore import get_docstore

from . import audit
from .common import Actor, ServiceError, new_id, now, require_role

log = logging.getLogger("salesassist")

COLLECTION = "kb_docs"
KINDS = ("policy", "faq", "guide", "spec_sheet", "other")
MAX_BODY_BYTES = 100 * 1024
MAX_TITLE = 200
SEED_FILE = Path(__file__).with_name("mock_data") / "knowledge_docs.json"
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
SYNC_PARALLEL = 5
STOP_WORDS = {
    "a", "an", "the", "is", "are", "of", "to", "in", "on", "for", "and", "or", "do", "does",
    "i", "me", "my", "it", "this", "that", "what", "how", "can", "with", "be", "at", "about",
}  # fmt: skip


# ---------------------------------------------------------------- text helpers


def slugify(text: str, limit: int = 50) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit].strip("-")
    return slug or "doc"


def to_html(title: str, body: str) -> str:
    """Plain text or simple markdown (# headings, - lists, blank-line paragraphs) as HTML."""
    out = [f"<h1>{html.escape(title)}</h1>"]
    paragraph: list[str] = []
    in_list = False

    def flush() -> None:
        nonlocal in_list
        if paragraph:
            out.append(f"<p>{html.escape(' '.join(paragraph))}</p>")
            paragraph.clear()
        if in_list:
            out.append("</ul>")
            in_list = False

    for line in body.splitlines():
        text = line.strip()
        heading = re.match(r"^(#{1,4})\s+(.*)$", text)
        bullet = re.match(r"^[-*]\s+(.*)$", text)
        if not text:
            flush()
        elif heading:
            flush()
            level = len(heading.group(1)) + 1
            out.append(f"<h{level}>{html.escape(heading.group(2))}</h{level}>")
        elif bullet:
            if paragraph:
                flush()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{html.escape(bullet.group(1))}</li>")
        else:
            if in_list:
                flush()
            paragraph.append(text)
    flush()
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title></head>\n<body>\n" + "\n".join(out) + "\n</body></html>\n"
    )


class _TextExtractor(HTMLParser):
    BLOCKS = frozenset({"p", "div", "br", "li", "tr", "ul", "ol", "table", "section", "article"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n" + "#" * min(int(tag[1]), 4) + " ")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False
        elif re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_to_text(raw: str) -> tuple[str, str]:
    """(title, plain text with simple markdown headings and lists) from an HTML page."""
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return parser.title.strip(), text


# ---------------------------------------------------------------- the data store (network)


def data_store() -> str:
    return os.getenv("KNOWLEDGE_DATA_STORE", "").strip()


def configured() -> bool:
    return bool(data_store())


def _project_of(store: str) -> str:
    return os.getenv("GOOGLE_CLOUD_PROJECT", "").strip() or store.split("/")[1]


def _endpoint(store: str) -> str:
    match = re.search(r"/locations/([a-z0-9-]+)/", store)
    location = match.group(1) if match else "global"
    host = "discoveryengine.googleapis.com"
    host = host if location == "global" else f"{location}-{host}"
    return f"https://{host}/v1/{store}/branches/default_branch/documents"


@functools.cache
def _session():
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return AuthorizedSession(credentials)


def _call(method: str, url: str, **kwargs) -> dict:
    store = data_store()
    headers = {"X-Goog-User-Project": _project_of(store), "Content-Type": "application/json"}
    response = _session().request(method, url, headers=headers, timeout=30, **kwargs)
    if response.status_code >= 400:
        try:
            message = response.json()["error"]["message"]
        except Exception:
            message = response.text[:200]
        error = RuntimeError(f"Discovery Engine answered {response.status_code}: {message}")
        error.status = response.status_code  # type: ignore[attr-defined]
        raise error
    return response.json() if response.content else {}


def _remote_upsert(doc: dict, create: bool) -> None:
    """Create (documentId) or patch (allowMissing) one document in the data store."""
    base = _endpoint(data_store())
    content = {
        "mimeType": "text/html",
        "rawBytes": base64.b64encode(to_html(doc["title"], doc["body"]).encode()).decode(),
    }
    body = {
        "id": doc["id"],
        "structData": {"title": doc["title"], "kind": doc.get("kind", "other")},
        "content": content,
    }
    if create:
        try:
            _call("POST", base, params={"documentId": doc["id"]}, json=body)
            return
        except RuntimeError as error:
            if getattr(error, "status", 0) != 409:
                raise
    name = f"{data_store()}/branches/default_branch/documents/{doc['id']}"
    _call(
        "PATCH",
        f"{base.split('/v1/')[0]}/v1/{name}",
        params={"allowMissing": "true"},
        json={"name": name, **body},
    )


def _remote_delete(doc_id: str) -> None:
    base = _endpoint(data_store())
    try:
        _call("DELETE", f"{base}/{doc_id}")
    except RuntimeError as error:
        if getattr(error, "status", 0) != 404:
            raise


def _remote_list_ids() -> list[str]:
    """Ids of every document in the data store."""
    base = _endpoint(data_store())
    ids: list[str] = []
    token = ""
    while True:
        params = {"pageSize": 100, **({"pageToken": token} if token else {})}
        page = _call("GET", base, params=params)
        ids += [d["name"].rsplit("/", 1)[-1] for d in page.get("documents", [])]
        token = page.get("nextPageToken", "")
        if not token:
            return ids


async def _push(doc: dict, create: bool) -> dict:
    """Sync one stored document and record the result on it. Returns the stored document."""
    if not configured():
        return doc
    try:
        await asyncio.to_thread(_remote_upsert, doc, create)
        patch = {"index_status": "indexed", "index_error": ""}
    except Exception as error:
        log.warning("knowledge: sync of %s failed: %s", doc["id"], error)
        patch = {"index_status": "error", "index_error": str(error)[:300]}
    updated = await get_docstore().update(COLLECTION, doc["id"], patch)
    return updated or {**doc, **patch}


# ---------------------------------------------------------------- reads


def _sort_key(doc: dict) -> tuple:
    return (doc.get("kind", ""), doc.get("title", "").lower())


async def list_docs(kind: str = "", q: str = "") -> list[dict]:
    docs = await get_docstore().list(COLLECTION, [("kind", "==", kind)] if kind else [])
    words = q.lower().split()
    if words:
        docs = [d for d in docs if all(w in f"{d['title']} {d['body']}".lower() for w in words)]
    return sorted(docs, key=_sort_key)


async def get_doc(doc_id: str) -> dict | None:
    return await get_docstore().get(COLLECTION, str(doc_id))


async def counts() -> dict:
    docs = await get_docstore().list(COLLECTION)
    by = {"indexed": 0, "pending": 0, "error": 0}
    for doc in docs:
        by[doc.get("index_status", "pending")] = by.get(doc.get("index_status", "pending"), 0) + 1
    return {"docs": len(docs), **by}


# ---------------------------------------------------------------- writes


def _check(title, kind, body) -> tuple[str, str, str]:
    title = str(title or "").strip()
    kind = str(kind or "other").strip()
    body = str(body or "").strip()
    problems = []
    if not title:
        problems.append("The title is required.")
    elif len(title) > MAX_TITLE:
        problems.append(f"The title can have at most {MAX_TITLE} characters.")
    if kind not in KINDS:
        problems.append(f"The kind must be one of: {', '.join(KINDS)}.")
    if not body:
        problems.append("The text is required.")
    elif len(body.encode()) > MAX_BODY_BYTES:
        problems.append("The text is too long: the limit is 100 KB.")
    if problems:
        raise ServiceError("invalid", problems[0], problems)
    return title, kind, body


async def _free_id(base: str) -> str:
    store = get_docstore()
    candidate = base
    while await store.get(COLLECTION, candidate):
        candidate = f"{base[:55]}-{new_id()[:6]}"
    return candidate


async def create_doc(
    title: str, kind: str, body: str, actor: Actor, doc_id: str | None = None
) -> dict:
    require_role(actor, "manager")
    title, kind, body = _check(title, kind, body)
    if doc_id:
        if not ID_PATTERN.match(doc_id):
            raise ServiceError("invalid", "The document id must be lowercase letters, digits and dashes.")
        if await get_doc(doc_id):
            raise ServiceError("conflict", f"Document {doc_id} already exists.")
    else:
        doc_id = await _free_id(slugify(title))
    doc = {
        "id": doc_id,
        "title": title,
        "kind": kind,
        "body": body,
        "updated_at": now(),
        "updated_by": actor.get("email", ""),
        "index_status": "pending",
        "index_error": "",
    }
    await get_docstore().set(COLLECTION, doc_id, doc)
    await audit.record(actor, "create", "knowledge", doc_id, f"Added document {title}.", after=_brief(doc))
    return await _push(doc, create=True)


async def update_doc(doc_id: str, patch: dict, actor: Actor) -> dict:
    require_role(actor, "manager")
    unknown = set(patch) - {"title", "kind", "body"}
    if unknown:
        raise ServiceError("invalid", f"Unknown fields: {', '.join(sorted(unknown))}.")
    current = await get_doc(doc_id)
    if current is None:
        raise ServiceError("not_found", f"Document {doc_id} does not exist.")
    title, kind, body = _check(
        patch.get("title", current["title"]),
        patch.get("kind", current["kind"]),
        patch.get("body", current["body"]),
    )
    doc = {
        **current,
        "title": title,
        "kind": kind,
        "body": body,
        "updated_at": now(),
        "updated_by": actor.get("email", ""),
        "index_status": "pending",
        "index_error": "",
    }
    await get_docstore().set(COLLECTION, doc_id, doc)
    await audit.record(
        actor, "update", "knowledge", doc_id, f"Changed document {title}.",
        before=_brief(current), after=_brief(doc),
    )  # fmt: skip
    return await _push(doc, create=False)


async def delete_doc(doc_id: str, actor: Actor) -> dict:
    require_role(actor, "manager")
    current = await get_doc(doc_id)
    if current is None:
        raise ServiceError("not_found", f"Document {doc_id} does not exist.")
    await get_docstore().delete(COLLECTION, doc_id)
    await audit.record(
        actor, "delete", "knowledge", doc_id, f"Deleted document {current['title']}.",
        before=_brief(current),
    )  # fmt: skip
    error = ""
    if configured():
        try:
            await asyncio.to_thread(_remote_delete, doc_id)
        except Exception as problem:
            log.warning("knowledge: delete of %s in the data store failed: %s", doc_id, problem)
            error = str(problem)[:300]
    return {"id": doc_id, "deleted": True, "index_error": error}


def _brief(doc: dict) -> dict:
    """The audit trail keeps titles and sizes, not whole texts."""
    return {k: doc[k] for k in ("id", "title", "kind") if k in doc} | {"chars": len(doc.get("body", ""))}


async def reindex_all(actor: Actor) -> dict:
    """Pushes every document to the data store and removes documents there that are not in
    kb_docs. Returns counts."""
    require_role(actor, "manager")
    docs = await list_docs()
    result = {
        "configured": configured(),
        "docs": len(docs),
        "indexed": 0,
        "errors": [],  # one plain sentence per problem
        "removed": 0,
        "messages": [],  # notes, not problems
    }
    if not configured():
        result["messages"].append("KNOWLEDGE_DATA_STORE is not set, so nothing was sent.")
        await audit.record(actor, "other", "knowledge", "all", "Asked for a reindex (no data store set).")
        return result
    gate = asyncio.Semaphore(SYNC_PARALLEL)

    async def one(doc: dict) -> dict:
        async with gate:
            return await _push(doc, create=False)

    for doc in await asyncio.gather(*(one(d) for d in docs)):
        if doc["index_status"] == "indexed":
            result["indexed"] += 1
        else:
            result["errors"].append(f"{doc['id']}: {doc['index_error']}")
    try:
        remote = await asyncio.to_thread(_remote_list_ids)
    except Exception as error:
        result["errors"].append(f"Could not list the data store: {str(error)[:200]}")
        remote = []
    keep = {d["id"] for d in docs}
    for stranger in (i for i in remote if i not in keep):
        try:
            await asyncio.to_thread(_remote_delete, stranger)
            result["removed"] += 1
        except Exception as error:
            result["errors"].append(f"{stranger}: {str(error)[:200]}")
    result["errors"] = result["errors"][:20]
    await audit.record(
        actor, "other", "knowledge", "all",
        f"Reindexed {result['indexed']} of {len(docs)} documents; removed {result['removed']} others.",
    )  # fmt: skip
    return result


# ---------------------------------------------------------------- search


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP_WORDS]


def _snippet(body: str, words: list[str], size: int = 240) -> str:
    flat = re.sub(r"\s+", " ", re.sub(r"[#*]+", "", body)).strip()
    lower = flat.lower()
    hits = [i for i in (lower.find(w) for w in words) if i >= 0]
    start = max(0, min(hits) - 60) if hits else 0
    piece = flat[start : start + size].strip()
    return ("..." if start else "") + piece + ("..." if start + size < len(flat) else "")


async def _keyword_search(query: str, max_results: int) -> dict:
    words = _tokens(query)
    scored = []
    if words:
        for doc in await get_docstore().list(COLLECTION):
            title, body = doc["title"].lower(), doc["body"].lower()
            score = sum(3 * (w in title) + min(body.count(w), 5) for w in words)
            if score:
                scored.append((score, doc))
    scored.sort(key=lambda item: (-item[0], item[1]["title"]))
    return {
        "status": "ok",
        "results": [
            {
                "title": d["title"],
                "doc_id": d["id"],
                "kind": d["kind"],
                "snippet": _snippet(d["body"], words),
            }
            for _, d in scored[:max_results]
        ],
    }


@functools.cache
def _search_tool(store: str, max_results: int):
    """ADK's prebuilt Discovery Engine search, built on first use (it looks up credentials)."""
    from google.adk.tools import DiscoveryEngineSearchTool

    return DiscoveryEngineSearchTool(data_store_id=store, max_results=max_results)


def _plain(content: str) -> str:
    """Snippet text without HTML tags."""
    text = re.sub(r"</?(?:p|br|div|li|ul|ol|tr|td|th|h[1-6])\b[^>]*>", " ", content or "")
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text))).strip()


async def _remote_search(query: str, max_results: int) -> dict:
    try:
        tool = _search_tool(data_store(), max_results)
        raw = await asyncio.to_thread(tool.discovery_engine_search, query)
    except Exception as error:
        log.warning("knowledge: search failed: %s", error)
        return {"status": "error", "retryable": True, "message": "The knowledge search is not available right now.", "results": []}
    if raw.get("status") != "success":
        log.warning("knowledge: search error: %s", raw.get("error_message"))
        return {"status": "error", "retryable": True, "message": "The knowledge search is not available right now.", "results": []}
    by_title = {d["title"].strip().lower(): d for d in await get_docstore().list(COLLECTION)}
    results = []
    for item in raw.get("results", [])[:max_results]:
        title = (item.get("title") or "").strip()
        known = by_title.get(title.lower())
        url = item.get("url") or ""
        guess = re.sub(r"\.[a-z]+$", "", url.rstrip("/").rsplit("/", 1)[-1]) if url else ""
        results.append(
            {
                "title": title or (known or {}).get("title", ""),
                "doc_id": known["id"] if known else guess,
                "kind": known["kind"] if known else "other",
                "snippet": _plain(item.get("content", ""))[:400],
            }
        )
    return {"status": "ok", "results": results}


async def search(query: str, max_results: int = 4) -> dict:
    """{"status":"ok","results":[{"title","doc_id","kind","snippet"}]}. The Gemini Enterprise
    data store when KNOWLEDGE_DATA_STORE is set, else a keyword search over kb_docs."""
    query = (query or "").strip()
    max_results = max(1, min(int(max_results or 4), 10))
    if not query:
        return {"status": "ok", "results": []}
    if configured():
        return await _remote_search(query, max_results)
    return await _keyword_search(query, max_results)


# ---------------------------------------------------------------- seed


ACRONYMS = {"ram": "RAM", "os": "OS", "gps": "GPS", "nfc": "NFC", "usb": "USB", "wifi": "Wi-Fi", "hdmi": "HDMI", "ip": "IP"}


def _label(key: str) -> str:
    words = [ACRONYMS.get(w.lower(), w) for w in str(key).split("_")]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def spec_sheet(product: dict) -> str:
    """Spec sheet text from a catalogue product: facts only, no prices (prices come from systems)."""
    lines = [
        f"# Spec sheet: {product['name']}",
        "",
        "Demo document with mock data for a prototype.",
        "",
        f"- SKU: {product['sku']}",
        f"- Brand: {product['brand']}",
        f"- Category: {str(product['category']).replace('_', ' ')}",
    ]
    if product.get("ram_gb"):
        lines.append(f"- Memory: {product['ram_gb']} GB RAM")
    if product.get("storage_gb"):
        lines.append(f"- Storage: {product['storage_gb']} GB")
    if product.get("use_cases"):
        lines.append(f"- Good for: {', '.join(product['use_cases'])}")
    if product.get("gst_rate_pct") is not None:
        lines.append(f"- GST rate: {product['gst_rate_pct']} percent")
    if product.get("hsn_code"):
        lines.append(f"- HSN code: {product['hsn_code']}")
    lines += ["", "## Specifications", ""]
    lines += [f"- {_label(k)}: {v}" for k, v in product.get("specs", {}).items()]
    lines += ["", "Price, stock and offers are not part of this sheet. Ask for the current figures."]
    return "\n".join(lines)


async def _catalog_products() -> list[dict]:
    try:
        from app.systems.catalog import get_catalog

        return await get_catalog().list_products()
    except ImportError:
        log.warning("knowledge: the catalogue is not available, no spec sheets seeded")
        return []


async def ensure_seeded() -> None:
    """Builds the start documents when kb_docs is empty: store policy, generic guides and FAQs,
    and one spec sheet per catalogue product. Does not sync (scripts/sync_knowledge.py does)."""
    store = get_docstore()
    if await store.list(COLLECTION, limit=1):
        return
    stamp = now()
    docs = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    for product in await _catalog_products():
        docs.append(
            {
                "id": slugify(f"spec-{product['sku']}", 63),
                "title": f"Spec sheet: {product['name']}",
                "kind": "spec_sheet",
                "body": spec_sheet(product),
            }
        )
    for doc in docs:
        await store.set(
            COLLECTION,
            doc["id"],
            {**doc, "updated_at": stamp, "updated_by": "seed", "index_status": "pending", "index_error": ""},
        )
