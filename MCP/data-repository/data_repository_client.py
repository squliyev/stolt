"""Small client for the SciLifeLab Data Repository (https://figshare.scilifelab.se).

The repository runs on Figshare. Its public REST API (https://api.figshare.com/v2) needs
no login. The repository is Figshare institution 803: a main group (26201) plus many
subgroups (facilities, projects), all published on figshare.scilifelab.se. Most items have
DOIs 10.17044/scilifelab.<id>; some older ones have NBIS/BILS or figshare DOIs.

Standard library only. Used by server.py; also runs as a CLI:

    python3 data_repository_client.py overview
    python3 data_repository_client.py search "ancient DNA" [--type dataset] [--limit 5]
    python3 data_repository_client.py search Lundberg --field author
    python3 data_repository_client.py recent [--type dataset] [--limit 3]
    python3 data_repository_client.py item 10.17044/scilifelab.28351367.v1
    python3 data_repository_client.py files 35038009 [--limit 10]
    python3 data_repository_client.py versions 28351367

Only metadata is fetched: this client never downloads data files. Every result carries a
'provenance' block (source, exact API URL, retrieval time, licence when known) so whoever
reads it can cite where a fact came from.
"""

from __future__ import annotations

import argparse
import copy
import html
import http.client
import json
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

API = "https://api.figshare.com/v2"
# Verified 2026-12-01: OAI-PMH puts SciLifeLab items in set portal_803, and
# /articles?institution=803 returns exactly the items whose page is on figshare.scilifelab.se
# (main group 26201 plus dozens of subgroups such as 27020, 27041, 36135, 52950).
INSTITUTION_ID = 803
HOST = "figshare.scilifelab.se"
DOI_PREFIX = "10.17044/scilifelab."
SOURCE = "SciLifeLab Data Repository (Figshare, figshare.scilifelab.se)"
USER_AGENT = "stolt-agent-toolkit/0.1"
TIMEOUT = 15  # per request
DEADLINE = 25  # per call, including the one retry
VERSIONS_DEADLINE = 45  # list_versions fetches one URL per version
MAX_VERSION_FETCHES = 11  # newest 10 + v1
MAX_SEARCH_PAGES = 5
MAX_PAGE_SIZE = 1000  # Figshare rejects page_size > 1000
DESCRIPTION_CHARS = 1500
SEARCH_FIELDS = ("title", "description", "author", "keyword", "category")
# Verified 2026-12-01: these selectors work in search_for; ':tag:' gives "unknown selector".
KNOWN_SELECTORS = ("title", "description", "author", "keyword", "category", "doi", "resource_title")
# Figshare item types (defined_type_name). /v2/item_types omits some that the group uses.
ITEM_TYPES = (
    "dataset", "presentation", "educational resource", "online resource", "journal contribution",
    "poster", "software", "figure", "workflow", "media", "preprint", "thesis", "book",
    "conference contribution", "chapter", "report", "peer review", "model", "event", "service",
    "standard", "composition", "funding", "physical object", "data management plan", "monograph",
    "performance",
)


# Cheap live checks for drift monitoring: (description, function, args, check).
PROBES = (
    ("institution listing works", "overview", (), lambda r: r["total_items"] >= 500),
    ("subgroup item in scope", "item", (35142250,), lambda r: r["url"].startswith(f"https://{HOST}/")),
    ("single-word title search", "search", ("protein", 50, None, "title"), lambda r: r["total_matches"] > 0),
    ("largest metaJAM file", "files", (35038009, 1), lambda r: r["files"][0]["name"] == "gtdb_226.tar.gz"),
)


class DataRepositoryError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP

_CACHE: Dict[str, Tuple[float, Any]] = {}
# Striped locks: same key -> same lock, so concurrent calls for one URL fetch once.
_LOCKS = [threading.Lock() for _ in range(64)]
_LOCKS_GUARD = threading.Lock()
CACHE_SECONDS = 600


def _request(url: str, body: Optional[Dict[str, Any]] = None, timeout: float = TIMEOUT,
             deadline: float = DEADLINE) -> Optional[Any]:
    """GET (or POST JSON when body is given). Returns None on 404.

    Successful responses (and 404s) are cached in memory for 10 minutes, keyed by method, URL
    and body, so repeated tool calls don't trip Figshare's rate limit. Concurrent calls for the
    same key wait for one fetch. Callers get a deep copy, so they cannot alter the cache.
    Raises DataRepositoryError on failure.
    """
    data = json.dumps(body, sort_keys=True).encode("utf-8") if body is not None else None
    key = f"{'POST' if data else 'GET'} {url} {data.decode('utf-8') if data else ''}"
    with _LOCKS[hash(key) % len(_LOCKS)]:
        hit = _CACHE.get(key)
        now = time.monotonic()
        if hit and now - hit[0] < CACHE_SECONDS:
            return copy.deepcopy(hit[1])
        result = _fetch(url, data, timeout, deadline)
        now = time.monotonic()
        with _LOCKS_GUARD:
            for k in [k for k, (t, _) in _CACHE.items() if now - t >= CACHE_SECONDS]:
                del _CACHE[k]
            _CACHE[key] = (now, result)
        return copy.deepcopy(result)


def _fetch(url: str, data: Optional[bytes], timeout: float, deadline: float = DEADLINE) -> Optional[Any]:
    """One HTTP call, with one retry on a timeout or connection error (and on 5xx for GET only:
    a search POST that fails with 5xx fails the same way again). Total time <= deadline s."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    start = time.monotonic()
    last: Optional[Exception] = None
    for attempt in range(2):
        remaining = deadline - (time.monotonic() - start)
        if attempt and remaining < 3:
            break
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=min(timeout, remaining)) as resp:
                raw = resp.read()
            try:
                return json.loads(raw.decode("utf-8"))
            except ValueError as e:
                raise DataRepositoryError(f"Figshare returned a non-JSON response for {url}.") from e
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code >= 500 and data is None and attempt == 0:
                last = e
                time.sleep(1)
                continue
            if e.code in (403, 429):
                raise DataRepositoryError(
                    f"HTTP {e.code} from {url}. Figshare temporarily blocks clients that send many "
                    "requests in a short time (some networks/proxies also block api.figshare.com). "
                    "Wait a minute and make fewer calls; do not retry in a loop."
                ) from e
            raise DataRepositoryError(f"HTTP {e.code} from {url}: {_error_message(e)}") from e
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError,
                http.client.HTTPException) as e:
            last = e
            if attempt == 0:
                time.sleep(1)
                continue
    host = urllib.parse.urlparse(url).hostname
    raise DataRepositoryError(
        f"Could not get {url} (one retry, {deadline:.0f} s limit): {last}. Check that {host} is "
        "reachable (in a sandbox with an egress allowlist, allow api.figshare.com)."
    )


def _error_message(e: urllib.error.HTTPError) -> str:
    try:
        raw = e.read().decode("utf-8", "replace")
    except Exception:
        return str(e.reason or "")
    try:
        return json.loads(raw).get("message") or raw[:200]
    except (ValueError, AttributeError):
        return strip_html(raw)[:200] or str(e.reason or "")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _provenance(url: str, body: Optional[Dict[str, Any]] = None,
                licence: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p: Dict[str, Any] = {"source": SOURCE, "api_url": url, "retrieved_at": _now()}
    if body is not None:
        p["method"] = "POST"
        p["request_body"] = body
    if licence is not None:
        p["licence"] = licence
    return p


# --------------------------------------------------------------------------- helpers

class _Stripper(HTMLParser):
    BLOCK = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def strip_html(text: Optional[str]) -> str:
    """HTML -> plain text. Keeps paragraph breaks, drops tags, unescapes entities."""
    if not text:
        return ""
    s = _Stripper()
    s.feed(text)
    s.close()
    out = html.unescape("".join(s.parts)).replace("\xa0", " ")
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r" *\n *", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _truncate(text: str, limit: int) -> Tuple[str, bool]:
    if limit <= 0 or len(text) <= limit:
        return text, False
    return text[:limit].rsplit(" ", 1)[0] + " […]", True


def human_size(n: Optional[int]) -> Optional[str]:
    """Bytes -> decimal units (1 GB = 10^9 bytes), e.g. 402986032119 -> '403.0 GB'."""
    if n is None:
        return None
    size = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if unit == "B":
            if size < 1000:
                return f"{int(size)} B"
        elif round(size, 1) < 1000:
            return f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} TB"


_DOI_RE = re.compile(r"10\.17044/scilifelab\.(\d+)(?:\.v(\d+))?", re.IGNORECASE)
_URL_RE = re.compile(r"/articles/(?:[^/]+/)*?(\d{5,})(?:(?:/versions)?/(\d{1,4}))?/?$")


def _checked(article_id: int, version: Optional[int]) -> Tuple[int, Optional[int]]:
    if article_id < 1:
        raise DataRepositoryError(f"Item id must be a positive number, not {article_id}.")
    if version is not None and version < 1:
        raise DataRepositoryError(f"Versions start at 1 (.v1); '.v{version}' does not exist.")
    return article_id, version


def parse_reference(ref: Any) -> Tuple[int, Optional[int]]:
    """Article id (and version, if pinned) from an id, DOI or Figshare URL.

    Accepts 35038009, '10.17044/scilifelab.35038009', '...35038009.v1',
    'https://doi.org/10.17044/scilifelab.35038009.v1' and
    '[https://]figshare.scilifelab.se/articles/dataset/<slug>/35038009[/1]'.
    """
    if isinstance(ref, bool):
        raise DataRepositoryError(f"'{ref}' is not an item id.")
    if isinstance(ref, int):
        return _checked(ref, None)
    text = str(ref).strip()
    if re.fullmatch(r"\d+", text, re.ASCII):
        return _checked(int(text), None)
    m = _DOI_RE.search(text)
    if m:
        return _checked(int(m.group(1)), int(m.group(2)) if m.group(2) else None)
    if re.search(r"\b10\.\d{4,9}/", text):
        raise DataRepositoryError(
            f"'{text}' is not a {DOI_PREFIX}<id> DOI, so the item id cannot be read from it. "
            "Some older SciLifeLab items have other DOIs (e.g. 10.17044/NBIS/...): find them with "
            "search_items (':doi: <DOI>') or give the item's numeric id or figshare.scilifelab.se URL."
        )
    if "figshare" in text.lower():
        url = text if re.match(r"https?://", text, re.I) else "https://" + text
        m = _URL_RE.search(urllib.parse.urlparse(url).path)
        if m:
            return _checked(int(m.group(1)), int(m.group(2)) if m.group(2) else None)
        if "/files/" in url or "ndownloader" in url:
            raise DataRepositoryError(
                f"'{text}' is a file link, not an item. Give the item's DOI or /articles/ URL."
            )
    raise DataRepositoryError(
        f"Could not read an item id from '{text}'. Give a numeric id (e.g. 35038009), a DOI "
        f"({DOI_PREFIX}<id>[.vN]) or a figshare.scilifelab.se/articles/... URL."
    )


def _published_date(a: Dict[str, Any]) -> Optional[str]:
    return a.get("publishedDate") or a.get("published_date") or None


def _summary(a: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": a.get("id"),
        "title": strip_html(a.get("title")),
        "type": a.get("defined_type_name"),
        "doi": a.get("doi"),
        "published_date": (_published_date(a) or "")[:10] or None,
        "url": a.get("url_public_html"),
    }


def normalise_type(item_type: Optional[str]) -> Optional[str]:
    """'Datasets', 'online_resources' -> 'dataset', 'online resource'. Unknown types raise."""
    if not item_type or not item_type.strip():
        return None
    t = re.sub(r"[\s_-]+", " ", item_type.strip().lower())
    plural = {"theses": "thesis", "media": "media"}
    for cand in (t, plural.get(t, t), t[:-1] if t.endswith("s") else t):
        if cand in ITEM_TYPES:
            return cand
    raise DataRepositoryError(
        f"Unknown item_type '{item_type}'. Valid types: {', '.join(ITEM_TYPES)}. "
        "This repository mostly has dataset, presentation, educational resource, online resource, "
        "journal contribution, poster, software, figure and workflow."
    )


def _filter_type(items: List[Dict[str, Any]], item_type: Optional[str]) -> List[Dict[str, Any]]:
    if not item_type:
        return items
    return [a for a in items if (a.get("defined_type_name") or "").lower() == item_type]


def _drop_unpublished(items: List[Dict[str, Any]], notes: List[str]) -> List[Dict[str, Any]]:
    """Search can return items with no published_date; their public pages are 404."""
    kept = [a for a in items if _published_date(a)]
    if len(kept) < len(items):
        ids = ", ".join(str(a.get("id")) for a in items if not _published_date(a))
        notes.append(f"Dropped {len(items) - len(kept)} unpublished item(s) without a public page (id {ids}).")
    return kept


def _clamp(limit: int, hi: int = MAX_PAGE_SIZE) -> int:
    return max(1, min(int(limit), hi))


def _fetch_item(article_id: int, version: Optional[int]) -> Tuple[Dict[str, Any], str]:
    """Item metadata (pinned version or latest) after the SciLifeLab scope check."""
    url = f"{API}/articles/{article_id}" + (f"/versions/{version}" if version is not None else "")
    d = _request(url)
    if d is None:
        if version is not None:
            vs = _request(f"{API}/articles/{article_id}/versions")
            if vs:
                have = ", ".join(f"v{v['version']}" for v in vs)
                raise DataRepositoryError(f"Item {article_id} has no version {version}. Versions: {have}.")
        raise DataRepositoryError(f"No public Figshare item with id {article_id} (HTTP 404).")
    if not _in_scope(d):
        raise DataRepositoryError(
            f"Item {article_id} ('{strip_html(d.get('title'))[:80]}', DOI {d.get('doi')}) is not a "
            f"SciLifeLab Data Repository item (its page is {d.get('url_public_html')}, not on {HOST}). "
            "This tool only covers figshare.scilifelab.se."
        )
    return d, url


def _in_scope(a: Dict[str, Any]) -> bool:
    host = urllib.parse.urlparse(a.get("url_public_html") or "").netloc.lower()
    return host == HOST or (a.get("doi") or "").lower().startswith(DOI_PREFIX)


def _licence(d: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    lic = d.get("license") or {}
    return {"name": lic.get("name"), "url": lic.get("url")} if lic else None


def _access_notes(d: Dict[str, Any]) -> List[str]:
    notes = []
    if d.get("is_metadata_record"):
        reason = strip_html(d.get("metadata_reason"))
        notes.append(
            "Metadata-only record: the data files are not stored in the repository"
            + (f" ({reason})" if reason else "")
            + ". How to get access is described in the item description."
        )
    if d.get("is_embargoed"):
        until = d.get("embargo_date")
        notes.append(
            f"Embargoed (embargo type '{d.get('embargo_type')}'"
            + (f", until {until}" if until else ", no end date given")
            + "): the files are not publicly available."
        )
    if ((d.get("license") or {}).get("name") or "").lower().startswith("restricted"):
        notes.append("Licence is 'Restricted Access': data are available on request or under "
                     "conditions, not openly.")
    return notes


def _all_items(order: bool = False) -> Tuple[List[Dict[str, Any]], str]:
    """Every public item of the SciLifeLab institution (all groups), paginated."""
    url = f"{API}/articles?institution={INSTITUTION_ID}&page_size={MAX_PAGE_SIZE}"
    if order:
        url += "&order=published_date&order_direction=desc"
    items: List[Dict[str, Any]] = []
    page = 1
    while True:
        rows = _request(f"{url}&page={page}") or []
        items += rows
        if len(rows) < MAX_PAGE_SIZE:
            break
        page += 1
    return items, f"{url}&page=1"


# --------------------------------------------------------------------------- API calls

def overview() -> Dict[str, Any]:
    """Size of the repository: number of public items, by item type."""
    items, url = _all_items()
    dates = sorted(date for a in items if (date := _published_date(a)))
    return {
        "total_items": len(items),
        "by_type": dict(Counter(a.get("defined_type_name") for a in items).most_common()),
        "groups": len({a.get("group_id") for a in items}),
        "oldest_published": dates[0][:10] if dates else None,
        "newest_published": dates[-1][:10] if dates else None,
        "notes": [f"Public, published items of the SciLifeLab Data Repository (Figshare institution "
                  f"{INSTITUTION_ID}: the main group 26201 and its subgroups). Counts change as items "
                  "are published. Not all items are datasets (also presentations, educational "
                  "resources, software, posters, ...)."],
        "provenance": _provenance(url),
    }


def _norm_title(text: str) -> str:
    return " " + re.sub(r"[\W_]+", " ", strip_html(text).lower()).strip() + " "


_SELECTOR = re.compile(r"(?:(?<=\s)|^):(\w+):")


def _prepare_query(query: str, field: Optional[str], notes: List[str]) -> Tuple[str, List[str]]:
    """Turn the user's query into Figshare's search_for, working around verified quirks.

    Returns the query to send and, for multi-word title phrases, the phrases that titles must
    contain (Figshare's ':title: "a b"' only matches whole titles).
    """
    q = (query or "").strip()
    if not q:
        raise DataRepositoryError("Empty search query.")
    q = _SELECTOR.sub(lambda m: f":{m.group(1).lower()}:", q)
    if q.count('"') % 2:
        i = q.rfind('"')
        q = (q[:i] + q[i + 1:]).strip()
        notes.append("Removed an unmatched double quote from the query.")
    if field and field not in SEARCH_FIELDS:
        raise DataRepositoryError(f"field must be one of {SEARCH_FIELDS}, not '{field}'.")
    # A query written as ':author: Emma Lundberg' is treated like field='author'.
    m = re.fullmatch(r":(\w+):\s*(.*)", q, re.S)
    if not field and m and m.group(1) in SEARCH_FIELDS and not _SELECTOR.search(m.group(2)):
        field, q = m.group(1), m.group(2).strip()
    for sel in _SELECTOR.findall(q):
        if sel not in KNOWN_SELECTORS:
            hint = " Use ':keyword:' for tags." if sel == "tag" else ""
            raise DataRepositoryError(
                f"Figshare search does not support ':{sel}:'.{hint} "
                f"Supported: {', '.join(':' + s + ':' for s in KNOWN_SELECTORS)}."
            )
    if re.search(r"\sAND\s", q):
        # Verified: 'cancer AND plasma' returns 100+ loosely related items, 'cancer plasma' 7.
        q2 = re.sub(r"\s+AND\s+", " ", q)
        notes.append(f"Searched '{q2}' instead of '{q}': Figshare mishandles 'AND', and "
                     "space-separated terms are already combined with AND.")
        q = q2
    excluded = re.findall(r"(?:^|\s)NOT\s+(\"[^\"]*\"|\S+)", q)
    if excluded or re.search(r"(?:^|\s)NOT(?:\s|$)", q):
        # Verified: 'cancer NOT plasma' gives 48 hits, more than 'cancer' alone (38).
        q = " ".join(re.sub(r"(?:^|\s)NOT(?:\s+(\"[^\"]*\"|\S+))?", " ", q).split())
        notes.append(f"Figshare does not support NOT, so the exclusion ({', '.join(excluded) or 'NOT'}) "
                     "was dropped: check the results for it yourself.")
    if not q or re.fullmatch(r"(\s*:\w+:\s*)+", q):
        raise DataRepositoryError("The query has no search words (only a selector or operators). "
                                  "Example: ':title: proteomics' or field='author', query='Emma Lundberg'.")
    text = re.sub(r'(?:^|\s):\w+:|"|\bOR\b', " ", q)
    if len(re.sub(r"\s+", "", text)) < 3:
        raise DataRepositoryError(f"Query '{q}' is too short: Figshare needs at least 3 characters.")

    phrases: List[str] = []
    if field:
        terms = [" ".join(t.replace('"', " ").split()) for t in re.split(r"\s+OR\s+", q)]
        terms = [t for t in terms if t]
        if field == "title" and any(" " in t for t in terms):
            # ':title: "a b"' only matches whole titles and ':title: a b' matches ANY word, so
            # search the words as free text, then keep titles containing a phrase.
            phrases = [_norm_title(t) for t in terms]
            q = terms[0] if len(terms) == 1 else " OR ".join(f'"{t}"' if " " in t else t for t in terms)
            notes.append("Title phrase search: searched the words in all metadata, then kept items "
                         "whose title contains the phrase.")
        elif field == "title":
            # Single words: ':title: protein' works, but ':title: "protein"' matches nothing
            # (a quoted value after :title: must equal the whole title).
            q = " OR ".join(f":title: {t}" for t in terms)
        else:
            # Unquoted words after a selector match ANY word ('Emma Lundberg' would also find
            # 'Emma Torell'); quoted, the phrase is matched. Verified for author, keyword,
            # category and description.
            q = " OR ".join(f':{field}: "{t}"' for t in terms)
        if field == "author":
            notes.append("Author search matches names in the author list; confirm with get_item.")
    return q, phrases


def search(query: str, limit: int = 10, item_type: Optional[str] = None,
           field: Optional[str] = None) -> Dict[str, Any]:
    """Search item metadata (title, description, keywords, categories, authors) in the whole
    SciLifeLab Data Repository (institution 803: main group and subgroups).

    item_type (e.g. 'dataset', 'software', 'presentation'; plurals are fine) is applied before
    the limit. field ('title', 'description', 'author', 'keyword', 'category') restricts the
    search; several words are searched as one phrase ('Emma Lundberg', 'ancient DNA'), and
    'A OR B' searches either. NOT is not supported by Figshare and is dropped (with a note).
    published_date in the results is the date of the item's latest version.
    """
    item_type = normalise_type(item_type)
    notes: List[str] = []
    q, phrases = _prepare_query(query, field, notes)

    body = {"search_for": q, "institution": INSTITUTION_ID, "page_size": MAX_PAGE_SIZE}
    url = f"{API}/articles/search"
    raw: List[Dict[str, Any]] = []
    lower_bound = False
    for page in range(1, MAX_SEARCH_PAGES + 1):
        chunk = _request(url, {**body, "page": page}) or []
        raw += chunk
        if len(chunk) < MAX_PAGE_SIZE:
            break
    else:
        lower_bound = True
        notes.append(f"Stopped after {len(raw)} hits ({MAX_SEARCH_PAGES} pages): total_matches is a "
                     "lower bound. Narrow the query.")
    rows = [a for a in raw if _in_scope(a)]
    rows = _drop_unpublished(rows, notes)
    if phrases:
        rows = [a for a in rows if any(p in _norm_title(a.get("title") or "") for p in phrases)]
    matched = _filter_type(rows, item_type)
    limit = _clamp(limit)

    if not rows:
        notes.append(
            f"No item metadata matched '{q}'. Only titles, descriptions, keywords, categories and "
            "authors are searched, not the contents of data files, so this does not prove the "
            "repository has no such data. Try synonyms or broader terms, and say what you searched."
        )
    elif item_type and not matched:
        types = dict(Counter(a.get("defined_type_name") for a in rows))
        notes.append(f"{len(rows)} items matched, but none of type '{item_type}'. Types found: {types}.")
    return {
        "query": q,
        "item_type": item_type,
        "total_matches": len(rows),
        "total_is_lower_bound": lower_bound,
        "matches_of_type": len(matched) if item_type else None,
        "shown": min(limit, len(matched)),
        "items": [_summary(a) for a in matched[:limit]],
        "notes": notes,
        "provenance": _provenance(url, {**body, "page": 1}),
    }


def recent(limit: int = 10, item_type: Optional[str] = None) -> Dict[str, Any]:
    """Most recently published items, newest first; item_type is applied before the limit.

    Ordered by the date of each item's latest version, so a new version of an old item counts
    as recent.
    """
    limit = _clamp(limit)
    item_type = normalise_type(item_type)
    if item_type:
        # Same cached listing as overview(), sorted here.
        rows, url = _all_items()
        rows = sorted((a for a in rows if _published_date(a)),
                      key=lambda a: _published_date(a) or "", reverse=True)
    else:
        url = (f"{API}/articles?institution={INSTITUTION_ID}&page_size={limit}&page=1"
               "&order=published_date&order_direction=desc")
        rows = _request(url) or []
    rows = _filter_type(rows, item_type)
    notes = ["published_date is the date of the latest version; use list_versions for the first."]
    if not item_type:
        notes.append("Items of all types; pass item_type='dataset' for datasets only.")
    return {
        "item_type": item_type,
        "shown": min(limit, len(rows)),
        "items": [_summary(a) for a in rows[:limit]],
        "notes": notes,
        "provenance": _provenance(url),
    }


def item(ref: Any, description_chars: int = DESCRIPTION_CHARS) -> Dict[str, Any]:
    """Cleaned metadata for one item. A DOI ending in .vN (or URL ending in /N) pins that version.

    published_date is the date of the returned version (for the latest version, not the first
    publication); first_online_date is when the item first went online (any version).
    description_chars <= 0 leaves the description out.
    """
    article_id, version = parse_reference(ref)
    d, url = _fetch_item(article_id, version)
    if version is not None:
        vlist = _request(f"{API}/articles/{article_id}/versions") or []
        latest = max((v["version"] for v in vlist), default=d.get("version"))
    else:
        latest = d.get("version")
    if description_chars > 0:
        desc, truncated = _truncate(strip_html(d.get("description")), description_chars)
    else:
        desc, truncated = None, False
    file_rows = d.get("files") or []
    biggest = max(file_rows, key=lambda f: f.get("size") or 0) if file_rows else None
    notes = _access_notes(d)
    if d.get("version") != latest:
        notes.append(f"This is version {d.get('version')}; the latest is version {latest}. "
                     "Metadata such as the licence can differ between versions.")
    elif (latest or 1) > 1:
        notes.append(f"Latest of {latest} versions; published_date is this version's date, not the first "
                     "publication. Licence and files can differ between versions (see list_versions).")
    if not file_rows and d.get("size"):
        notes.append(f"No files are listed although Figshare reports {human_size(d.get('size'))} of data: "
                     "the files are hidden (embargo or restricted access).")
    if truncated:
        notes.append(f"Description truncated to {description_chars} characters; full text at the item URL.")
    lic = _licence(d)
    return {
        "id": d.get("id"),
        "title": strip_html(d.get("title")),
        "type": d.get("defined_type_name"),
        "doi": d.get("doi"),
        "doi_url": f"https://doi.org/{d['doi']}" if d.get("doi") else None,
        "version": d.get("version"),
        "latest_version": latest,
        "published_date": (_published_date(d) or "")[:10] or None,
        "first_online_date": _first_online(d),
        "modified_date": (d.get("modified_date") or "")[:10] or None,
        "url": d.get("url_public_html"),
        "license": lic,
        "authors": [
            {"name": a.get("full_name"), **({"orcid": a["orcid_id"]} if a.get("orcid_id") else {})}
            for a in d.get("authors") or []
        ],
        "keywords": d.get("tags") or [],
        "categories": [c.get("title") for c in d.get("categories") or []],
        "description": desc,
        "description_truncated": truncated,
        "citation": strip_html(d.get("citation")),
        "funding": [f.get("title") for f in d.get("funding_list") or [] if f.get("title")],
        "references": d.get("references") or [],
        "related_resource": ({"title": d.get("resource_title"), "doi_or_url": d.get("resource_doi")}
                             if d.get("resource_title") or d.get("resource_doi") else None),
        "is_metadata_record": bool(d.get("is_metadata_record")),
        "is_embargoed": bool(d.get("is_embargoed")),
        "embargo": ({"type": d.get("embargo_type"), "until": d.get("embargo_date"),
                     "reason": strip_html(d.get("embargo_reason")) or None}
                    if d.get("is_embargoed") else None),
        "file_count": len(file_rows),
        "total_size_bytes": d.get("size"),
        "total_size": human_size(d.get("size")),
        "largest_file": ({"name": biggest.get("name"), "size_bytes": biggest.get("size"),
                          "size": human_size(biggest.get("size"))} if biggest else None),
        "notes": notes,
        "provenance": _provenance(url, licence=lic),
    }


def _first_online(d: Dict[str, Any]) -> Optional[str]:
    """timeline.firstOnline (set when an item has several versions; verified: 28351367 ->
    2025-06-11 = v1 date), else timeline.posted for single-version items."""
    t = d.get("timeline") or {}
    return (t.get("firstOnline") or t.get("posted") or "")[:10] or None


def files(ref: Any, limit: int = 50, sort: str = "size") -> Dict[str, Any]:
    """Files of one item: names, sizes, checksums and links. Nothing is downloaded.

    Latest version: the complete list from /files (paginated; the API default is only 10).
    Pinned version (.vN): the files recorded for that version. sort = 'size' or 'name'.
    """
    article_id, version = parse_reference(ref)
    d, item_url = _fetch_item(article_id, version)
    if version is not None:
        rows: List[Dict[str, Any]] = d.get("files") or []
        url = item_url
    else:
        url = f"{API}/articles/{article_id}/files?page_size={MAX_PAGE_SIZE}"
        rows, page = [], 1
        while True:
            chunk = _request(f"{url}&page={page}") or []
            rows += chunk
            if len(chunk) < MAX_PAGE_SIZE:
                break
            page += 1
        url += "&page=1"
    if sort == "name":
        rows = sorted(rows, key=lambda f: (f.get("name") or "").lower())
    else:
        rows = sorted(rows, key=lambda f: f.get("size") or 0, reverse=True)
    total = sum(f.get("size") or 0 for f in rows)
    limit = _clamp(limit)
    notes = _access_notes(d)
    if not rows and d.get("size"):
        notes.append(f"No public files, but Figshare declares {human_size(d.get('size'))} of data for this "
                     "item (hidden by embargo or restricted access).")
    if not rows and not notes:
        notes.append("No files listed for this item.")
    if len(rows) > limit:
        notes.append(f"Showing {limit} of {len(rows)} files (sorted by {sort}); totals cover all files.")
    if rows:
        notes.append("Links are for the user. Do not download files yourself; check the size first.")
    lic = _licence(d)
    return {
        "id": d.get("id"),
        "title": strip_html(d.get("title")),
        "doi": d.get("doi"),
        "version": d.get("version"),
        "license": lic,
        "file_count": len(rows),
        "total_size_bytes": total,
        "total_size": human_size(total),
        "declared_size_bytes": d.get("size"),
        "declared_size": human_size(d.get("size")),
        "files": [
            {
                "name": f.get("name"),
                "size_bytes": f.get("size"),
                "size": human_size(f.get("size")),
                "mimetype": f.get("mimetype") if f.get("mimetype") not in (None, "", "undefined") else None,
                "md5": f.get("computed_md5") or f.get("supplied_md5") or None,
                "is_link_only": bool(f.get("is_link_only")),
                "download_url": f.get("download_url"),
            }
            for f in rows[:limit]
        ],
        "notes": notes,
        "provenance": _provenance(url, licence=lic),
    }


def versions(ref: Any) -> Dict[str, Any]:
    """All versions of an item, each with its DOI, date, licence and size.

    Details are fetched for at most the newest 10 versions plus v1, within VERSIONS_DEADLINE s;
    other versions are listed by number and DOI only.
    """
    article_id, _ = parse_reference(ref)
    d, _ = _fetch_item(article_id, None)  # also the scope check
    url = f"{API}/articles/{article_id}/versions"
    listed = sorted(_request(url) or [], key=lambda v: v["version"])
    wanted = {v["version"] for v in listed[-(MAX_VERSION_FETCHES - 1):]} | {1}
    rows, urls, skipped, failed = [], [url], [], []
    start = time.monotonic()
    m = re.fullmatch(r"(.+)\.v\d+", d.get("doi") or "")
    base = m.group(1) if m else None
    for v in listed:
        remaining = VERSIONS_DEADLINE - (time.monotonic() - start)
        vd = None
        if v["version"] not in wanted or remaining < 3:
            skipped.append(v["version"])
        elif failed:  # after one failure (often a 403 block), don't hammer the API
            failed.append(v["version"])
        else:
            try:
                vd = _request(v["url"], deadline=min(DEADLINE, remaining))
                urls.append(v["url"])
            except DataRepositoryError:
                failed.append(v["version"])
        if vd is None:
            rows.append({"version": v["version"], "doi": f"{base}.v{v['version']}" if base else None,
                         "details_fetched": False})
            continue
        rows.append({
            "version": v["version"],
            "doi": vd.get("doi"),
            "published_date": (_published_date(vd) or "")[:10] or None,
            "license": (vd.get("license") or {}).get("name"),
            "file_count": len(vd.get("files") or []),
            "total_size": human_size(vd.get("size")),
            "details_fetched": True,
        })
    notes = ["Cite the version used (DOI suffix .vN). A DOI without .vN resolves to the latest version."]
    if skipped:
        notes.append(f"Details not fetched for versions {skipped} (at most the newest "
                     f"{MAX_VERSION_FETCHES - 1} and v1, within {VERSIONS_DEADLINE} s per call); "
                     "use get_item with the .vN DOI for one of them.")
    if failed:
        notes.append(f"Details not fetched for versions {failed}: a request failed (timeout or HTTP "
                     "error), so the rest were not tried. Use get_item with the .vN DOI later.")
    prov = _provenance(url, licence=_licence(d))
    prov["api_urls"] = urls
    return {
        "id": article_id,
        "title": strip_html(d.get("title")),
        "latest_version": d.get("version"),
        "first_published": _first_online(d) if len(listed) > 1 else
        min((r["published_date"] for r in rows if r.get("published_date")), default=None),
        "versions": rows,
        "notes": notes,
        "provenance": prov,
    }


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Query the SciLifeLab Data Repository (figshare.scilifelab.se).")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("overview", help="number of items, by type")

    s = sub.add_parser("search", help="search item metadata")
    s.add_argument("query")
    s.add_argument("--type", dest="item_type", help="e.g. dataset, software, presentation")
    s.add_argument("--field", choices=SEARCH_FIELDS)
    s.add_argument("--limit", type=int, default=10)

    r = sub.add_parser("recent", help="newest items")
    r.add_argument("--type", dest="item_type")
    r.add_argument("--limit", type=int, default=10)

    i = sub.add_parser("item", help="metadata for an id, DOI (.vN pins a version) or URL")
    i.add_argument("ref")
    i.add_argument("--description-chars", type=int, default=DESCRIPTION_CHARS,
                   help="0 leaves the description out")

    f = sub.add_parser("files", help="file names, sizes and links (never downloads)")
    f.add_argument("ref")
    f.add_argument("--limit", type=int, default=50)
    f.add_argument("--sort", choices=("size", "name"), default="size")

    v = sub.add_parser("versions", help="all versions of an item")
    v.add_argument("ref")

    a = p.parse_args(argv)
    try:
        if a.cmd == "overview":
            out: Any = overview()
        elif a.cmd == "search":
            out = search(a.query, a.limit, a.item_type, a.field)
        elif a.cmd == "recent":
            out = recent(a.limit, a.item_type)
        elif a.cmd == "item":
            out = item(a.ref, a.description_chars)
        elif a.cmd == "files":
            out = files(a.ref, a.limit, a.sort)
        else:
            out = versions(a.ref)
    except DataRepositoryError as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
