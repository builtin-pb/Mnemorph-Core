#!/usr/bin/env python3
"""eprint: a small MCP server that gives agents the Cryptology ePrint Archive.

- eprint_search searches a local index of every paper's metadata (title,
  authors, abstract, category, dates, license). The index is harvested over
  OAI-PMH, which ePrint offers under CC0 for exactly this; its robots.txt bars
  automated use of /search, and the RSS feed holds only recent papers.
- eprint_paper reads one paper's page: affiliations, publication info,
  keywords, history, license and BibTeX.
- eprint_read returns the text of a paper's PDF. ePrint serves PDFs only to
  web browsers (a Cloudflare check turns scripts away) and its robots.txt
  disallows automated PDF downloads, so the server never fetches them from
  ePrint: it reads a copy the user saved or, failing that, fetches that one
  paper from Open Cryptology (opencryptology.org), an unofficial mirror whose
  robots.txt welcomes agents that fetch individual papers.

Standard library only (Python 3.9+); pdftotext from poppler extracts PDF text
when installed. Speaks MCP over stdio (newline-delimited JSON-RPC 2.0).
See eprint.md.
"""
import datetime as dt
import fcntl
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

VERSION = "0.2.0"
BASE = "https://eprint.iacr.org"
MIRROR = "https://opencryptology.org"
UA = "eprint-mcp/%s (Cryptology ePrint reader for AI assistants)" % VERSION
TIMEOUT = 60
STATE_DIR = os.path.expanduser(os.environ.get("EPRINT_MCP_STATE", "~/.local/state/eprint-mcp"))
DOWNLOADS_DIR = os.path.expanduser("~/Downloads")
SYNC_EVERY = dt.timedelta(hours=24)      # ePrint asks harvesters to refresh at most daily
SYNC_RETRY_AFTER = 600                   # seconds before retrying a failed background sync
OAI_PAUSE = 1.0                          # seconds between OAI-PMH pages
BUILD_WAIT = 45                          # seconds a search waits for a first harvest
DEFAULT_MAX_CHARS = 60000
OAI_NS = {"oai": "http://www.openarchives.org/OAI/2.0/", "dc": "http://purl.org/dc/elements/1.1/"}
CATEGORIES = {
    "applications": "Applications",
    "cryptanalysis": "Attacks and cryptanalysis",
    "protocols": "Cryptographic protocols",
    "foundations": "Foundations",
    "implementation": "Implementation",
    "public-key": "Public-key cryptography",
    "secret-key": "Secret-key cryptography",
}
ID_RE = re.compile(r"(?<!\d)((?:19|20)\d\d)/(\d{1,5})(?!\d)")
NO_AI_RE = re.compile(r"do\s+not\s+upload\s+to\s+ai\s+systems|ai\s+systems\s+must\s+stop\s+reading", re.I)


class ToolError(Exception):
    pass


class OAIError(ToolError):
    def __init__(self, code, msg):
        ToolError.__init__(self, "ePrint OAI-PMH error %s: %s" % (code, msg))
        self.code = code


# ---------------------------------------------------------------- basics

def paper_id(s):
    """Normalize 2022/678, ia.cr/2022/678, eprint URLs, .pdf links or cryptoeprint:2022/678 to YYYY/NNN."""
    m = ID_RE.search((s or "").strip())
    if not m:
        raise ToolError("Not an ePrint paper id or link: %r. Use the form 2022/678 or https://eprint.iacr.org/2022/678." % (s or "")[:200])
    return "%s/%03d" % (m.group(1), int(m.group(2)))


def paper_key(pid):
    year, num = pid.split("/")
    return int(year) * 100000 + int(num)


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def parse_stamp(s):
    try:
        return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def stamp(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def day(s):
    return (s or "")[:10]


def squash(s):
    return " ".join((s or "").split())


FOLD = str.maketrans({"ø": "o", "Ø": "o", "æ": "ae", "Æ": "ae", "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "ı": "i"})


def fold(s):
    """Lowercase and drop accents, so Damgard finds Damgård."""
    s = unicodedata.normalize("NFKD", (s or "").translate(FOLD))
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def name_tokens(s):
    return re.findall(r"[^\W_]+", fold(s))


def author_match(authors_folded, wanted):
    """1 if one author's name contains every word of `wanted` (a lone letter matches an initial)."""
    want = name_tokens(wanted)
    if not want:
        return 1
    for name in (authors_folded or "").split(";"):
        have = name_tokens(name)
        if all(any(h == w or (len(w) == 1 and h.startswith(w)) for h in have) for w in want):
            return 1
    return 0


def clip(text, max_chars):
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n\n[truncated at %d of %d characters; call again with a larger max_chars]" % (max_chars, len(text))


def strip_tags(s):
    return squash(html.unescape(re.sub(r"<[^>]+>", " ", s or "")))


# ---------------------------------------------------------------- HTTP

def http_get(url, tries=3):
    """GET url; return (status, headers, body bytes). Waits out 429/503 as OAI-PMH flow control asks."""
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt + 1 < tries:
                try:
                    wait = int(e.headers.get("Retry-After", "10"))
                except ValueError:
                    wait = 10
                time.sleep(max(1, min(wait, 60)))
                continue
            return e.code, e.headers, e.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt + 1 < tries:
                time.sleep(2 * (attempt + 1))
                continue
            raise ToolError("network error fetching %s: %s" % (url.split("?")[0], e))
    raise ToolError("could not fetch %s" % url.split("?")[0])


# ---------------------------------------------------------------- index

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
  n INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, title TEXT, authors TEXT, authors_folded TEXT,
  abstract TEXT, category TEXT, license TEXT, submitted TEXT, updated TEXT, withdrawn INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS papers_updated ON papers(updated);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
# The full-text index reads its text from `papers` instead of keeping a second copy.
FTS_SQL = ("CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(title, authors, abstract, content='papers', "
           "content_rowid='n', tokenize='porter unicode61 remove_diacritics 2')")


def db():
    os.makedirs(STATE_DIR, exist_ok=True)
    con = sqlite3.connect(os.path.join(STATE_DIR, "index.sqlite3"), timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    con.execute(FTS_SQL)
    con.create_function("author_match", 2, author_match, deterministic=True)
    return con


def get_meta(con):
    return dict(con.execute("SELECT key, value FROM meta"))


def set_meta(con, **kv):
    con.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(k, str(v)) for k, v in kv.items()])


def parse_oai(body):
    """Return (records, resumption token or None, token expiry or None, complete list size or None)."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise ToolError("ePrint returned unreadable OAI-PMH XML: %s" % e)
    err = root.find("oai:error", OAI_NS)
    if err is not None:
        if err.get("code") == "noRecordsMatch":
            return [], None, None, 0
        raise OAIError(err.get("code"), squash(err.text))
    lr = root.find("oai:ListRecords", OAI_NS)
    if lr is None:
        raise ToolError("ePrint's OAI-PMH reply has no ListRecords element")
    recs = []
    for r in lr.findall("oai:record", OAI_NS):
        h = r.find("oai:header", OAI_NS)
        try:
            pid = paper_id(h.findtext("oai:identifier", "", OAI_NS))
        except ToolError:
            continue
        dc = r.find("oai:metadata/{http://www.openarchives.org/OAI/2.0/oai_dc/}dc", OAI_NS)
        get = (lambda tag: [squash(e.text) if tag != "description" else (e.text or "").strip()
                            for e in dc.findall("dc:" + tag, OAI_NS) if e.text]) if dc is not None else (lambda tag: [])
        dates = get("date")
        recs.append({
            "id": pid, "title": (get("title") or [""])[0], "authors": get("creator"),
            "abstract": (get("description") or [""])[0], "category": (get("subject") or [""])[0],
            "license": (get("rights") or [""])[0], "submitted": dates[0] if dates else "",
            "updated": h.findtext("oai:datestamp", "", OAI_NS).strip(),
            "deleted": h.get("status") == "deleted",
        })
    tok = lr.find("oai:resumptionToken", OAI_NS)
    token = (tok.text or "").strip() if tok is not None else ""
    size = tok.get("completeListSize") if tok is not None else None
    return recs, token or None, (tok.get("expirationDate") if tok is not None else None), int(size) if size else None


def store(con, rec):
    """Insert or update one record. ePrint sends withdrawn papers as deleted records without metadata:
    a known paper keeps its text and is marked withdrawn; an unknown one is skipped."""
    n = paper_key(rec["id"])
    if rec["deleted"] and not rec["title"]:
        con.execute("UPDATE papers SET withdrawn = 1, updated = ? WHERE n = ?", (rec["updated"], n))
        return
    old = con.execute("SELECT title, authors, abstract FROM papers WHERE n = ?", (n,)).fetchone()
    if old:
        con.execute("INSERT INTO papers_fts(papers_fts, rowid, title, authors, abstract) VALUES ('delete',?,?,?,?)",
                    (n,) + tuple(old))
    authors = "; ".join(rec["authors"])
    con.execute("INSERT OR REPLACE INTO papers VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (n, rec["id"], rec["title"], authors, fold(authors), rec["abstract"], rec["category"],
                 rec["license"], rec["submitted"], rec["updated"], int(rec["deleted"])))
    con.execute("INSERT INTO papers_fts(rowid, title, authors, abstract) VALUES (?,?,?,?)",
                (n, rec["title"], authors, rec["abstract"]))


def sync(force=False, log=None):
    """Bring the index up to date over OAI-PMH and return a one-line summary.

    A first run harvests every record (about 60 pages); later runs fetch only
    records changed since the last one. A file lock keeps concurrent servers
    from harvesting twice; an interrupted first harvest resumes from its token.
    """
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, "sync.lock"), "w") as lockf:
        try:
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "another process is updating the index"
        con = db()
        try:
            m = get_meta(con)
            last = parse_stamp(m.get("last_sync"))
            if m.get("complete") == "1" and last and not force and utcnow() - last < SYNC_EVERY:
                return "index is fresh (updated %s)" % m["last_sync"]
            if m.get("complete") == "1" and m.get("max_datestamp"):
                since = parse_stamp(m["max_datestamp"]) - dt.timedelta(days=1)
                params = {"verb": "ListRecords", "metadataPrefix": "oai_dc", "from": stamp(since)}
            else:
                exp = parse_stamp(m.get("resume_expires"))
                if m.get("resume_token") and exp and exp > utcnow() + dt.timedelta(minutes=2):
                    params = {"verb": "ListRecords", "resumptionToken": m["resume_token"]}
                else:
                    params = {"verb": "ListRecords", "metadataPrefix": "oai_dc"}
            first = m.get("complete") != "1"
            pages = records = withdrawn = 0
            while True:
                status, _, body = http_get(BASE + "/oai?" + urllib.parse.urlencode(params))
                try:
                    if status != 200:
                        raise ToolError("ePrint OAI-PMH returned HTTP %s" % status)
                    recs, token, expires, size = parse_oai(body)
                except OAIError as e:
                    if e.code == "badResumptionToken" and "resumptionToken" in params:
                        with con:
                            set_meta(con, resume_token="")
                        params = {"verb": "ListRecords", "metadataPrefix": "oai_dc"}
                        continue
                    raise
                page_max = max((r["updated"] for r in recs), default="")
                with con:
                    for r in recs:
                        store(con, r)
                    pending = max(get_meta(con).get("pending_max", ""), page_max)
                    set_meta(con, pending_max=pending)
                    if first:
                        set_meta(con, resume_token=token or "", resume_expires=expires or "")
                    if size:
                        set_meta(con, list_size=size)
                pages += 1
                records += len(recs)
                withdrawn += sum(1 for r in recs if r["deleted"])
                if log:
                    log("page %d: %d records%s" % (pages, records, " of %d" % size if size else ""))
                if not token:
                    break
                params = {"verb": "ListRecords", "resumptionToken": token}
                time.sleep(OAI_PAUSE)
            with con:
                m = get_meta(con)
                set_meta(con, complete="1", last_sync=stamp(utcnow()), resume_token="", resume_expires="",
                         max_datestamp=max(m.get("max_datestamp", ""), m.get("pending_max", "")), pending_max="")
            if first:
                with con:
                    con.execute("INSERT INTO papers_fts(papers_fts) VALUES ('optimize')")
                con.execute("VACUUM")
            total = con.execute("SELECT count(*) FROM papers").fetchone()[0]
            return "%s %d records (%d withdrawn) in %d pages; index holds %d papers" % (
                "harvested" if first else "updated", records, withdrawn, pages, total)
        finally:
            con.close()


_sync = {"thread": None, "error": None, "error_at": 0.0}


def sync_running_elsewhere():
    try:
        with open(os.path.join(STATE_DIR, "sync.lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        return False
    except OSError:
        return True


def start_background_sync():
    t = _sync["thread"]
    if (t and t.is_alive()) or time.time() - _sync["error_at"] < SYNC_RETRY_AFTER:
        return

    def run():
        try:
            sync()
            _sync["error"] = None
        except Exception as e:  # report through search notes, never crash the server
            _sync["error"], _sync["error_at"] = "%s: %s" % (type(e).__name__, e), time.time()
            print("eprint sync failed: %s" % _sync["error"], file=sys.stderr)

    _sync["thread"] = threading.Thread(target=run, daemon=True)
    _sync["thread"].start()


def index_state(con):
    m = get_meta(con)
    count = con.execute("SELECT count(*) FROM papers").fetchone()[0]
    return m, count


def open_index():
    """Open the index, refreshing it in the background when stale and waiting briefly for a first harvest."""
    con = db()
    m, count = index_state(con)
    last = parse_stamp(m.get("last_sync"))
    if m.get("complete") != "1" or not last or utcnow() - last >= SYNC_EVERY:
        start_background_sync()
    note = None
    if m.get("complete") != "1":
        deadline = time.time() + BUILD_WAIT
        while time.time() < deadline:
            t = _sync["thread"]
            if not ((t and t.is_alive()) or sync_running_elsewhere()):
                break
            time.sleep(2)
            m, count = index_state(con)
            if m.get("complete") == "1":
                break
        if m.get("complete") != "1":
            size = m.get("list_size") or "about 29,000"
            note = ("The local index is still being built (%d of %s papers so far), so results may miss papers; "
                    "search again in a minute or two." % (count, size))
            if _sync["error"]:
                note += " The last harvest attempt failed: %s" % _sync["error"]
    elif _sync["error"]:
        note = "The daily index refresh failed (%s); results may miss papers posted since %s." % (
            _sync["error"], day(m.get("last_sync")))
    return con, m, count, note


# ---------------------------------------------------------------- search

FTS_TOKEN = re.compile(r'"[^"]*"?|[()]|[^\s()"]+')
FTS_COLUMNS = ("title", "authors", "abstract")


def fts_query(q):
    """Turn a user query into FTS5 syntax. Returns (match expression, plain terms, uses operators).

    Plain words must all appear. Words with punctuation (zero-knowledge,
    Fiat-Shamir, O'Neill) become phrases, which FTS5 otherwise rejects.
    "phrases", AND/OR/NOT, parentheses, prefix* and title:/authors:/abstract:
    filters pass through.
    """
    out, plain, ops, col = [], [], False, ""
    for tok in FTS_TOKEN.findall(q or ""):
        if tok.startswith('"'):
            body = tok.strip('"').replace('"', "")
            if re.search(r"\w", body):
                out.append(col + '"%s"' % body)
                ops = True
            col = ""
            continue
        if tok in ("(", ")", "AND", "OR", "NOT"):
            out.append(tok)
            ops = True
            continue
        m = re.match(r"(?i)(title|authors|author|abstract):(.*)$", tok)
        if m:
            col = ("authors" if m.group(1).lower() == "author" else m.group(1).lower()) + ":"
            tok = m.group(2)
            ops = True
            if not tok:
                continue
        star = tok.endswith("*")
        word = tok.rstrip("*")
        if not re.search(r"\w", word):
            continue
        term = word if re.fullmatch(r"\w+", word) else '"%s"' % word.replace('"', "")
        if star:
            term += "*"
            ops = True
        out.append(col + term)
        if not col and not star:
            plain.append(term)
        col = ""
    return " ".join(out), plain, ops


def resolve_category(c):
    if not c:
        return None
    c = c.strip().lower()
    for k, v in CATEGORIES.items():
        if c in (k, v.lower()):
            return v
    raise ToolError("Unknown category %r. Use one of: %s." % (c, ", ".join(CATEGORIES)))


def fmt_authors(authors, limit=6):
    names = [a for a in (authors or "").split("; ") if a]
    if len(names) > limit:
        return ", ".join(names[:limit]) + ", … (%d authors)" % len(names)
    return ", ".join(names) or "(no authors listed)"


def fmt_dates(submitted, updated):
    s, u = day(submitted), day(updated)
    return "posted %s" % s + (", revised %s" % u if u and u != s else "")


MIRROR_PER_PAGE = 20  # results per call of the mirror's /api/search and /api/fulltext


def mirror_json(path, params):
    url = "%s%s?%s" % (MIRROR, path, urllib.parse.urlencode(params))
    try:
        status, _, body = http_get(url)
    except ToolError as e:
        raise ToolError("Full-text search needs the Open Cryptology mirror, which could not be reached (%s). If this "
                        "network blocks opencryptology.org, search without full_text." % e)
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ToolError("The Open Cryptology mirror answered HTTP %s without JSON." % status)
    if status != 200 or data.get("error"):
        raise ToolError("The Open Cryptology mirror refused the search (HTTP %s): %s" % (
            status, data.get("message") or data.get("error")))
    return data


def full_text_search(args, query):
    """eprint_search with full_text: the mirror's ranked search, or its page-by-page text search."""
    paper = paper_id(args["paper"]) if args.get("paper") else None
    sort = args.get("sort") or "relevance"
    year_from, year_to = args.get("year_from"), args.get("year_to")
    other = [k for k in ("author", "category", "since") if args.get(k)]
    if other:
        raise ToolError("full_text cannot filter by %s; it takes query, paper, year_from, year_to and sort." % ", ".join(other))
    if sort not in ("relevance", "newest"):
        raise ToolError("With full_text, sort must be 'relevance' or 'newest'.")
    if not query:
        raise ToolError("full_text needs a query: words, \"phrases\" or prefix*.")
    pages = sort == "newest" or paper
    if (year_from or year_to) and not pages:
        raise ToolError("With full_text, year_from and year_to need sort='newest' or paper.")
    offset = max(0, int(args.get("offset", 0)))
    if not pages:
        data = mirror_json("/api/search", {"q": query, "sort": "relevance", "page": offset // MIRROR_PER_PAGE + 1})
        results = data.get("results") or []
        start = ((data.get("page") or 1) - 1) * MIRROR_PER_PAGE
        total = data.get("total") or 0
        parts = ["ePrint full-text search: %s — %d paper%s ranked by title, authors, abstract and PDF text, showing %s." % (
            query, total, "" if total == 1 else "s",
            "%d–%d" % (start + 1, start + len(results)) if results else "none")]
        if data.get("total_all_terms") is not None and data["total_all_terms"] < total:
            parts.append("%d contain every word in title, authors or abstract; the others match some words, the PDF "
                         "text or, for queries of four or more words, the meaning." % data["total_all_terms"])
        for i, r in enumerate(results, start + 1):
            lines = ["%d. %s · %s%s" % (i, r.get("id"), squash(r.get("title")), " [withdrawn]" if r.get("withdrawn") else ""),
                     "   %s · %s · posted %s" % (fmt_authors("; ".join(r.get("authors") or [])),
                                                r.get("category") or "no category", day(r.get("submitted")))]
            best = r.get("best_page")
            if best:
                lines.append("   PDF page %s: %s" % (best.get("page"), squash(best.get("snippet"))))
            elif r.get("snippet"):
                lines.append("   " + squash(r["snippet"]))
            parts.append("\n".join(lines))
        if data.get("next"):
            parts.append("More: offset=%d." % (start + MIRROR_PER_PAGE))
    else:
        q = query + (" id:%s" % paper if paper else "")
        if year_from or year_to:
            q += " year:%d..%d" % (int(year_from or 1996), int(year_to or utcnow().year))
        params = {"q": q}
        if offset:
            params["cursor"] = offset
        data = mirror_json("/api/fulltext", params)
        results = data.get("results") or []
        total = data.get("total") or 0
        parts = ["ePrint full-text pages: %s — %s%d PDF page%s contain every word, newest papers first; showing %d." % (
            q, "at least " if data.get("total_is_lower_bound") else "", total, "" if total == 1 else "s", len(results))]
        groups = []
        for r in results:
            if not groups or groups[-1][0].get("id") != r.get("id"):
                groups.append((r, []))
            groups[-1][1].append(r)
        for i, (r, hits) in enumerate(groups, 1):
            lines = ["%d. %s · %s%s" % (i, r.get("id"), squash(r.get("title") or "(title unknown)"),
                                        " [withdrawn]" if r.get("withdrawn") else ""),
                     "   " + fmt_authors("; ".join(r.get("authors") or []))]
            lines += ["   PDF page %s: %s" % (h.get("page"), squash(h.get("snippet"))) for h in hits]
            parts.append("\n".join(lines))
        cursor = urllib.parse.parse_qs(urllib.parse.urlparse(data.get("next") or "").query).get("cursor")
        if cursor:
            parts.append("More: offset=%s." % cursor[0])
    if not results:
        parts.append("Nothing matched. Try fewer words or a prefix like obfuscat*%s." % (
            ", or sort='relevance', which also ranks papers with some of the words" if pages else ""))
    parts.append("Source: the Open Cryptology mirror (unofficial); its text is machine-generated from each PDF. Read a "
                 "page with eprint_read(paper, pages='N'); cite the ePrint entry, https://eprint.iacr.org/<id>.")
    return clip("\n\n".join(parts), int(args.get("max_chars", DEFAULT_MAX_CHARS)))


def tool_eprint_search(args):
    query = (args.get("query") or "").strip()
    if args.get("full_text"):
        return full_text_search(args, query)
    if args.get("paper"):
        raise ToolError("paper works with full_text, to find pages inside one paper.")
    author = (args.get("author") or "").strip()
    category = resolve_category(args.get("category"))
    since = (args.get("since") or "").strip()
    if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        raise ToolError("since must be a date like 2026-11-01")
    year_from, year_to = args.get("year_from"), args.get("year_to")
    sort = args.get("sort") or ("relevance" if query else "newest")
    if sort not in ("relevance", "newest", "revised"):
        raise ToolError("sort must be 'relevance', 'newest' or 'revised'")
    if sort == "relevance" and not query:
        sort = "newest"
    limit = max(1, min(int(args.get("limit", 10)), 50))
    offset = max(0, int(args.get("offset", 0)))
    full = bool(args.get("full_abstracts"))
    if not (query or author or category or since or year_from or year_to):
        raise ToolError("Give a query or at least one filter (author, category, since, year_from, year_to).")

    con, m, count, note = open_index()
    try:
        where, params = [], []
        for a in [x for x in re.split(r"\s*;\s*", author) if x]:
            where.append("author_match(p.authors_folded, ?)")
            params.append(a)
        if category:
            where.append("p.category = ?")
            params.append(category)
        if since:
            where.append("p.updated >= ?")
            params.append(since)
        if year_from:
            where.append("p.n >= ?")
            params.append(int(year_from) * 100000)
        if year_to:
            where.append("p.n < ?")
            params.append((int(year_to) + 1) * 100000)
        order = {"newest": "p.n DESC", "revised": "p.updated DESC",
                 "relevance": "bm25(papers_fts, 10.0, 4.0, 1.0)"}[sort]
        loosened = False

        def run(match):
            if match:
                frm = "FROM papers_fts JOIN papers p ON p.n = papers_fts.rowid WHERE papers_fts MATCH ?"
                ps = [match] + params
                snip = "snippet(papers_fts, 2, '[', ']', '…', 40)"
            else:
                frm, ps, snip = "FROM papers p WHERE 1", list(params), "''"
            cond = "".join(" AND " + w for w in where)
            total = con.execute("SELECT count(*) " + frm + cond, ps).fetchone()[0]
            rows = con.execute("SELECT p.id, p.title, p.authors, p.category, p.submitted, p.updated, p.withdrawn, "
                               "p.abstract, %s %s%s ORDER BY %s LIMIT ? OFFSET ?" % (snip, frm, cond, order),
                               ps + [limit, offset]).fetchall()
            return total, rows

        match = None
        if query:
            match, plain, ops = fts_query(query)
            if not match:
                raise ToolError("The query has no searchable words.")
            try:
                total, rows = run(match)
            except sqlite3.OperationalError:
                match = " ".join(plain) or '"%s"' % re.sub(r'"', "", query)
                total, rows = run(match)
                ops = False
            if total == 0 and not ops and len(plain) > 1:
                match, loosened = " OR ".join(plain), True
                total, rows = run(match)
        else:
            total, rows = run(None)

        head = "ePrint search"
        if query:
            head += ": %s" % query
        filt = [x for x in [author and "author " + author, category, since and "since " + since,
                            (year_from or year_to) and "years %s–%s" % (year_from or "", year_to or "")] if x]
        if filt:
            head += " (%s)" % "; ".join(filt)
        shown = "%d–%d" % (offset + 1, offset + len(rows)) if rows else "none"
        head += " — %d match%s, showing %s, sorted by %s." % (total, "" if total == 1 else "es", shown, sort)
        parts = [head]
        if loosened:
            parts.append("No paper contains every word, so these contain some of them, best matches first.")
        if note:
            parts.append(note)
        for i, (pid, title, authors, cat, sub, upd, wd, abstract, snip) in enumerate(rows, offset + 1):
            lines = ["%d. %s · %s%s" % (i, pid, title, " [withdrawn]" if wd else ""),
                     "   %s · %s · %s" % (fmt_authors(authors), cat or "no category", fmt_dates(sub, upd))]
            if full:
                lines.append("   " + (abstract or "").replace("\n", "\n   "))
            else:
                flat = squash(abstract)
                lines.append("   " + (squash(snip) if snip else flat[:300] + ("…" if len(flat) > 300 else "")))
            parts.append("\n".join(lines))
        if total > offset + len(rows):
            parts.append("More: offset=%d." % (offset + len(rows)))
        if not rows and not note:
            parts.append("Nothing matched. Try fewer or broader words, a prefix like obfuscat*, or drop a filter.")
        parts.append("Index: %d papers, refreshed %s. Read one with eprint_paper or eprint_read; link "
                     "https://eprint.iacr.org/<id>." % (count, day(m.get("last_sync")) or "never"))
        return clip("\n\n".join(parts), int(args.get("max_chars", DEFAULT_MAX_CHARS)))
    finally:
        con.close()


# ---------------------------------------------------------------- paper page

def index_row(pid):
    try:
        con = db()
    except sqlite3.Error:
        return None
    try:
        r = con.execute("SELECT title, authors, abstract, category, license, submitted, updated, withdrawn "
                        "FROM papers WHERE id = ?", (pid,)).fetchone()
    finally:
        con.close()
    if not r:
        return None
    return dict(zip(("title", "authors", "abstract", "category", "license", "submitted", "updated", "withdrawn"), r))


def parse_paper_page(page):
    """Extract the fields of an eprint.iacr.org/YYYY/NNN page."""
    main = re.search(r"(?s)<main\b.*?</main>", page)
    page = main.group(0) if main else page
    out = {}
    m = re.search(r"(?s)<h3[^>]*>(.*?)</h3>", page)
    out["title"] = strip_tags(m.group(1)) if m else ""
    authors = []
    for block in re.findall(r'(?s)<div class="author">(.*?)</div>', page):
        name = re.search(r'(?s)<span class="authorName">(.*?)</span>', block)
        affs = [strip_tags(a).lstrip(", ") for a in re.findall(r'(?s)<span class="affiliation">(.*?)</span>', block)]
        orcid = re.search(r"orcid\.org/([0-9X-]{19})", block)
        authors.append({"name": strip_tags(name.group(1)) if name else strip_tags(block),
                        "affiliations": [a for a in affs if a], "orcid": orcid.group(1) if orcid else None})
    out["authors"] = authors
    m = re.search(r"(?s)<h5[^>]*>\s*Abstract\s*</h5>\s*<p[^>]*>(.*?)</p>", page)
    out["abstract"] = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    fields = {}
    for name, body in re.findall(r"(?s)<dt>\s*(.*?)\s*</dt>(.*?)(?=<dt>|</dl>)", page):
        fields[strip_tags(name)] = body
    out["category"] = strip_tags(fields.get("Category", ""))
    out["publication"] = strip_tags(fields.get("Publication info", ""))
    out["keywords"] = [strip_tags(k) for k in re.findall(r'(?s)<a[^>]*class="[^"]*\bkeyword\b[^"]*"[^>]*>(.*?)</a>',
                                                         fields.get("Keywords", ""))]
    out["history"] = [strip_tags(d) for d in re.findall(r"(?s)<dd[^>]*>(.*?)</dd>", fields.get("History", ""))
                      if "versions" not in d]
    lic = fields.get("License", "")
    href = re.search(r'href="([^"]+)"', lic)
    out["license"] = (strip_tags(lic) + (" (%s)" % href.group(1) if href else "")).strip()
    out["formats"] = [strip_tags(a) for a in re.findall(r"(?s)<a[^>]*>(.*?)</a>", fields.get("Available format(s)", ""))]
    out["formats"] = [f for f in out["formats"] if f]
    m = re.search(r'(?s)<pre id="bibtex">(.*?)</pre>', page)
    out["bibtex"] = html.unescape(m.group(1)).strip() if m else ""
    out["withdrawn"] = bool(out["history"]) and out["history"][0].lower().endswith("withdrawn")
    return out


def fmt_paper(pid, p):
    lines = ["ePrint %s: %s%s" % (pid, p["title"], " [WITHDRAWN]" if p.get("withdrawn") else ""),
             "URL: %s/%s · PDF: %s/%s.pdf" % (BASE, pid, BASE, pid)]
    names = []
    for a in p["authors"]:
        s = a["name"]
        if a.get("affiliations"):
            s += " (%s)" % "; ".join(a["affiliations"])
        if a.get("orcid"):
            s += " ORCID %s" % a["orcid"]
        names.append(s)
    lines.append("Authors: " + ("; ".join(names) or "(none listed)"))
    for label, key in [("Category", "category"), ("Publication info", "publication"), ("License", "license")]:
        if p.get(key):
            lines.append("%s: %s" % (label, p[key]))
    if p.get("keywords"):
        lines.append("Keywords: " + ", ".join(p["keywords"]))
    if p.get("history"):
        lines.append("History: " + "; ".join(p["history"]))
    if p.get("formats"):
        lines.append("Formats: " + ", ".join(p["formats"]))
    lines += ["", "Abstract:", p.get("abstract") or "(none)"]
    if p.get("bibtex"):
        lines += ["", "BibTeX:", p["bibtex"]]
    return "\n".join(lines)


def tool_eprint_paper(args):
    pid = paper_id(args.get("paper"))
    status, _, body = http_get("%s/%s" % (BASE, pid))
    if status == 200:
        p = parse_paper_page(body.decode("utf-8", "replace"))
        if p["title"]:
            return fmt_paper(pid, p)
    if status == 404:
        raise ToolError("ePrint has no paper %s." % pid)
    row = index_row(pid)
    if not row:
        raise ToolError("Could not read ePrint %s (HTTP %s), and it is not in the local index." % (pid, status))
    p = {"title": row["title"], "authors": [{"name": a} for a in row["authors"].split("; ") if a],
         "abstract": row["abstract"], "category": row["category"], "license": row["license"],
         "history": [fmt_dates(row["submitted"], row["updated"])], "withdrawn": row["withdrawn"]}
    return "[The paper page could not be read (HTTP %s); this record comes from the local index and lacks " \
           "affiliations, publication info, keywords and BibTeX.]\n\n%s" % (status, fmt_paper(pid, p))


# ---------------------------------------------------------------- full text

def pdftotext_path():
    for c in [os.environ.get("EPRINT_PDFTOTEXT"), shutil.which("pdftotext"),
              "/opt/homebrew/bin/pdftotext", "/usr/local/bin/pdftotext", "/usr/bin/pdftotext"]:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def parse_pages(spec, total):
    if not spec:
        return list(range(1, total + 1))
    pages = set()
    for part in str(spec).replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+)?)?", part)
        if not m:
            raise ToolError("pages must look like '3', '1-5', '10-' or '1,4-6'; got %r" % spec)
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else (total if part.endswith("-") else a)
        pages.update(range(max(1, a), min(b, total) + 1))
    if not pages:
        raise ToolError("No such pages: the paper has %d pages." % total)
    return sorted(pages)


def cached_pdf(pid):
    return os.path.join(STATE_DIR, "pdf", pid.replace("/", "-") + ".pdf")


def install_pdf(pid, write):
    """Atomically put a PDF into the cache under the paper's id; write(path) fills a temporary file."""
    dst = cached_pdf(pid)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=os.path.dirname(dst))
    os.close(fd)
    try:
        write(temporary)
        os.replace(temporary, dst)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return dst


def adopt_pdf(pid, file):
    """Copy a PDF the user saved into the cache under the paper's id, keeping its modification time."""
    src = os.path.abspath(os.path.expanduser(file))
    if not os.path.isfile(src):
        raise ToolError("No file at %s." % src)
    with open(src, "rb") as f:
        if f.read(5) != b"%PDF-":
            raise ToolError("%s is not a PDF." % src)
    if src == cached_pdf(pid):
        return src
    return install_pdf(pid, lambda tmp: shutil.copy2(src, tmp))


def fetch_mirror_pdf(pid):
    """Cache Open Cryptology's copy of one paper. Return (path, note), or (None, why it failed).

    The copy's modification time is set to when the mirror captured it, so the
    revision check in tool_eprint_read compares the right dates."""
    try:
        status, headers, body = http_get("%s/%s.pdf" % (MIRROR, pid))
    except ToolError as e:
        return None, str(e)
    if status != 200:
        return None, "HTTP %s" % status
    if not body.startswith(b"%PDF-"):
        return None, "it answered with something other than a PDF"

    def write(tmp):
        with open(tmp, "wb") as f:
            f.write(body)
    path = install_pdf(pid, write)
    captured = parse_stamp(headers.get("X-Captured-At"))
    if captured:
        os.utime(path, (captured.timestamp(), captured.timestamp()))
    note = "Source: the Open Cryptology mirror (%s/%s, unofficial)%s; cite the ePrint entry." % (
        MIRROR, pid, ", copy captured " + day(stamp(captured)) if captured else "")
    if headers.get("X-Withdrawn") == "1":
        note += " The authors withdrew this paper: say so if you rely on it."
    return path, note


def tool_eprint_read(args):
    pid = paper_id(args.get("paper"))
    max_chars = int(args.get("max_chars", DEFAULT_MAX_CHARS))
    row = index_row(pid) or {}
    path, source = cached_pdf(pid), None
    filename = os.path.basename(path)
    download = os.path.join(DOWNLOADS_DIR, filename)
    if args.get("file"):
        path = adopt_pdf(pid, args["file"])
    elif os.path.isfile(download) and (not os.path.isfile(path) or os.path.getmtime(download) > os.path.getmtime(path)):
        path = adopt_pdf(pid, download)  # a download newer than the cached copy replaces it
    elif not os.path.isfile(path):
        path, source = fetch_mirror_pdf(pid)
        if not path:
            raise ToolError(
                "No local copy of ePrint %s, and the Open Cryptology mirror could not supply one (%s). Open "
                "%s/%s.pdf in your browser, save it as ~/Downloads/%s, and call eprint_read again with the paper "
                "ID. For another filename or folder, pass its path as file. eprint_paper gives the abstract and "
                "full record meanwhile." % (pid, source, BASE, pid, filename))
    head = ["ePrint %s: %s" % (pid, row.get("title") or "(title not in local index)")]
    if row.get("authors"):
        head.append("Authors: " + fmt_authors(row["authors"], 12))
    head.append("URL: %s/%s%s" % (BASE, pid, " · License: " + row["license"] if row.get("license") else ""))
    if source:
        head.append(source)
    rev = parse_stamp(row.get("updated"))
    if rev and os.path.getmtime(path) < rev.timestamp():
        head.append("Note: this copy predates the paper's latest revision (%s); if that matters, ask the user to "
                    "save the current PDF from %s/%s.pdf as ~/Downloads/%s, then read it again."
                    % (day(row["updated"]), BASE, pid, filename))
    tool = pdftotext_path()
    if not tool:
        return "\n".join(head + [
            "pdftotext is not installed, so no text was extracted. Open the PDF at %s with your file reader, or "
            "have the user install poppler (macOS: brew install poppler; Debian/Ubuntu: apt install "
            "poppler-utils)." % path])
    try:
        r = subprocess.run([tool, "-enc", "UTF-8", path, "-"], capture_output=True, timeout=180)
    except subprocess.TimeoutExpired:
        raise ToolError("pdftotext timed out on %s; open the PDF at %s directly." % (pid, path))
    if r.returncode != 0:
        raise ToolError("pdftotext failed on %s: %s. The PDF is at %s." % (pid, r.stderr.decode("utf-8", "replace")[:300], path))
    texts = r.stdout.decode("utf-8", "replace").split("\f")
    if texts and not texts[-1].strip():
        texts.pop()
    if not texts:
        raise ToolError("pdftotext found no text in %s (a scanned paper?); open it with your file reader." % path)
    front = " ".join(" ".join(texts[:2]).split())
    if NO_AI_RE.search(front):
        os.remove(path)
        return "\n".join(head + [
            "Not read: the paper's first pages ask AI systems not to read it (the IACR AI policy's 'Do not upload "
            "to AI systems' notice). Tell the user; they can read it themselves at %s/%s." % (BASE, pid)])
    words = [w for w in name_tokens(row.get("title")) if len(w) > 3]
    folded = fold(front)
    if words and sum(w in folded for w in words) < len(words) / 2.0:
        head.append("Warning: the first pages do not seem to carry this paper's title; check that %s is ePrint %s."
                    % (path, pid))
    total = len(texts)
    wanted = parse_pages(args.get("pages"), total)
    body, used, shown = [], 0, []
    for n in wanted:
        chunk = "--- page %d ---\n%s" % (n, texts[n - 1].strip())
        if body and used + len(chunk) > max_chars:
            break
        body.append(chunk[:max_chars] if not body else chunk)
        used += len(chunk)
        shown.append(n)
    rest = [n for n in wanted if n not in shown]
    head.append("Pages %s of %d. PDF: %s (open those pages with your file reader to see figures, tables or "
                "equations exactly)." % (span(shown), total, path))
    out = "\n".join(head) + "\n\n" + "\n\n".join(body)
    if rest:
        out += "\n\n[stopped at max_chars; continue with pages='%s']" % span(rest)
    elif len(body) == 1 and used > max_chars:
        out += "\n\n[page %d truncated at max_chars]" % shown[0]
    return out


def span(pages):
    """Compress [1,2,3,7] to '1-3,7'."""
    out, i = [], 0
    while i < len(pages):
        j = i
        while j + 1 < len(pages) and pages[j + 1] == pages[j] + 1:
            j += 1
        out.append(str(pages[i]) if i == j else "%d-%d" % (pages[i], pages[j]))
        i = j + 1
    return ",".join(out)


# ---------------------------------------------------------------- MCP

INSTRUCTIONS = (
    "Search and read the Cryptology ePrint Archive (eprint.iacr.org), the main preprint server for cryptography. "
    "For cryptography papers, search here first with eprint_search: it covers the whole archive, 1996 to today, "
    "through a local index; with full_text it searches inside the PDFs, to find where a term or definition appears "
    "or papers whose abstracts miss your words. Work never posted to ePrint needs other sources. Use eprint_paper for a paper's venue, "
    "keywords, affiliations and BibTeX, and eprint_read for full text: it reads a PDF the user saved or fetches one "
    "from Open Cryptology, an unofficial mirror. If neither has the paper, show the user the official PDF link and "
    "the filename to save in Downloads from the tool's message. ePrint papers are preprints whose claims the "
    "editors do not verify; 'Publication info' says whether one appeared at a venue. Cite papers as ePrint "
    "YYYY/NNN with their URL.")

MAX_CHARS_PROP = {"type": "integer", "description": "Truncate the output to this many characters (default 60000)."}
PAPER_PROP = {"type": "string", "description": "Paper id such as 2022/678, or an eprint.iacr.org or ia.cr link."}

TOOLS = [
    {
        "name": "eprint_search",
        "description": (
            "Search titles, authors and abstracts of every Cryptology ePrint paper (1996 to today) in a local index "
            "refreshed daily. Each result gives the paper id (YYYY/NNN), title, authors, category, posted and revised "
            "dates, and the matching part of the abstract. Plain words must all appear, with stemming ('signatures' "
            "matches 'signature'); a hyphenated term such as zero-knowledge matches as a phrase. Also accepts "
            "\"exact phrases\", OR, NOT, parentheses, prefix* and the column filters title:, authors: and abstract:. "
            "Without a query, the filters alone list papers: sort='newest' with since=<date> shows what is new. When "
            "no paper contains every plain word, it returns papers containing some of them and says so. With "
            "full_text it searches inside the PDFs instead, through the Open Cryptology mirror (opencryptology.org, "
            "unofficial): by default it ranks papers by title, authors, abstract and PDF text, matching queries of "
            "four or more words also by meaning, and gives each paper's best page; with sort='newest' or paper it "
            "lists every PDF page that contains all the words, newest papers first, for finding where a term or "
            "definition appears. Full-text results come 20 per call."),
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Search words or query syntax. Optional when a filter is given."},
            "author": {"type": "string", "description": "Only papers by this author: full name or surname, accents optional, initials allowed (M. Zhandry). Separate several required co-authors with ';'."},
            "category": {"type": "string", "enum": list(CATEGORIES), "description": "ePrint category."},
            "year_from": {"type": "integer", "description": "Earliest year in the paper id (the year it was first posted)."},
            "year_to": {"type": "integer", "description": "Latest year in the paper id, inclusive."},
            "since": {"type": "string", "description": "Only papers posted or revised on or after this date, YYYY-MM-DD."},
            "sort": {"type": "string", "enum": ["relevance", "newest", "revised"], "description": "relevance (default with a query); newest = most recently first posted (default without a query); revised = most recently posted or revised."},
            "limit": {"type": "integer", "description": "Results to return, 1 to 50 (default 10)."},
            "offset": {"type": "integer", "description": "For paging: the value the previous result's 'More: offset=' line gives."},
            "full_abstracts": {"type": "boolean", "description": "Return whole abstracts instead of the matching excerpt (default false)."},
            "full_text": {"type": "boolean", "description": "Search the papers' PDF text through the Open Cryptology mirror (needs network). Takes query, paper, year_from and year_to (with sort='newest' or paper) and sort relevance or newest."},
            "paper": {"type": "string", "description": "With full_text: only this paper (such as 2022/678), to find the PDF pages where the words appear."},
            "max_chars": MAX_CHARS_PROP}},
        "annotations": {"title": "Search ePrint", "readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "eprint_paper",
        "description": (
            "Show one ePrint paper's full record from its page: title, authors with affiliations and ORCID, abstract, "
            "category, publication info (the venue, if published), keywords, submission history, license and BibTeX. "
            "Does not download the PDF; use eprint_read for the text."),
        "inputSchema": {"type": "object", "properties": {"paper": PAPER_PROP}, "required": ["paper"]},
        "annotations": {"title": "ePrint paper record", "readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "eprint_read",
        "description": (
            "Return the text of one ePrint paper's PDF page by page. Uses the cached copy, or "
            "~/Downloads/YYYY-NNN.pdf when that is newer, else fetches the PDF once from Open Cryptology "
            "(opencryptology.org), an unofficial mirror holding nearly every ePrint paper, and caches it. If none has "
            "it, the error gives the official link for the user to save in a browser. Pass file to use a PDF saved "
            "under another name or folder. Text comes from pdftotext, so equations "
            "and tables are rough; the result gives the PDF's path so you can open the pages that matter with your "
            "file reader. Use pages to read part of a long paper, for example the introduction first. Warns when the "
            "copy's first page does not match the paper's title or predates its latest revision, and returns no text "
            "if the authors ask AI systems not to read the paper."),
        "inputSchema": {"type": "object", "properties": {
            "paper": PAPER_PROP,
            "file": {"type": "string", "description": "Path to a saved PDF, for another filename or folder, or to replace the cached copy."},
            "pages": {"type": "string", "description": "Pages to return, such as '1-5', '1,3,10-12' or '20-' (default all, up to max_chars)."},
            "max_chars": MAX_CHARS_PROP}, "required": ["paper"]},
        "annotations": {"title": "Read ePrint paper", "readOnlyHint": True, "openWorldHint": True},
    },
]

HANDLERS = {"eprint_search": tool_eprint_search, "eprint_paper": tool_eprint_paper, "eprint_read": tool_eprint_read}
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
_out_lock = threading.Lock()


def send(msg):
    with _out_lock:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def call_tool(mid, params):
    name, args = params.get("name"), params.get("arguments") or {}
    fn = HANDLERS.get(name)
    if not fn:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool: %s" % name}})
        return
    try:
        text, err = fn(args), False
    except ToolError as e:
        text, err = str(e), True
    except Exception as e:  # report, don't crash the server
        text, err = "internal error in %s: %s: %s" % (name, type(e).__name__, e), True
        print(text, file=sys.stderr)
    send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": err}})


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    params = msg.get("params") or {}
    if "id" not in msg:
        return  # notification
    if method == "initialize":
        want = params.get("protocolVersion")
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "eprint", "version": VERSION},
            "instructions": INSTRUCTIONS}})
        try:
            con = db()
            m, _ = index_state(con)
            con.close()
            last = parse_stamp(m.get("last_sync"))
            if m.get("complete") != "1" or not last or utcnow() - last >= SYNC_EVERY:
                start_background_sync()
        except (sqlite3.Error, OSError) as e:
            print("eprint: cannot open index: %s" % e, file=sys.stderr)
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        threading.Thread(target=call_tool, args=(mid, params), daemon=True).start()
    elif method is None:
        pass  # a response to something we never send
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % method}})


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("sync", "status"):
        # eprint_mcp.py sync [--force]: build or refresh the index; status: report it.
        try:
            if sys.argv[1] == "sync":
                print(sync(force="--force" in sys.argv, log=lambda s: print(s, file=sys.stderr)))
            else:
                con = db()
                m, count = index_state(con)
                folder = os.path.join(STATE_DIR, "pdf")
                pdfs = len([f for f in os.listdir(folder) if f.endswith(".pdf")]) if os.path.isdir(folder) else 0
                print("index: %s, %d papers, complete=%s, last sync %s; %d cached PDFs" % (
                    os.path.join(STATE_DIR, "index.sqlite3"), count, m.get("complete") == "1",
                    m.get("last_sync") or "never", pdfs))
        except ToolError as e:
            print("error: %s" % e, file=sys.stderr)
            sys.exit(1)
        return
    if len(sys.argv) > 1 and sys.argv[1] in HANDLERS:
        # CLI for agents without MCP: eprint_mcp.py eprint_search '{"query": "..."}'
        try:
            print(HANDLERS[sys.argv[1]](json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}))
        except ToolError as e:
            print("error: %s" % e, file=sys.stderr)
            sys.exit(1)
        return
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if isinstance(msg, dict):
            handle(msg)
        else:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "batches are not supported"}})


if __name__ == "__main__":
    main()
