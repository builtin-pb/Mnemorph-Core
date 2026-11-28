#!/usr/bin/env python3
"""x: a small MCP server that lets agents read and search X (Twitter) posts.

- x_read is free. It reads a post through the public FxTwitter API and falls
  back to X's own embed endpoint. It returns full text, media links, quoted
  posts, community notes, polls, X Articles and the posts it replies to.
- x_search and x_thread use the official X API v2 with an app Bearer token.
  X bills about $0.005 per post returned (pay-per-use credits).

Standard library only. Speaks MCP over stdio (newline-delimited JSON-RPC 2.0).
The Bearer token comes from $X_BEARER_TOKEN or the macOS Keychain item
"x-api-bearer"; it is never logged or returned. See x.md.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

VERSION = "0.1.0"
UA = "x-mcp/0.1 (research reader)"
TIMEOUT = 25
KEYCHAIN_SERVICE = "x-api-bearer"
PRICE_PER_POST = 0.005
PRICE_PER_USER = 0.010
STATE_DIR = os.path.expanduser(os.environ.get("X_MCP_STATE", "~/.local/state/x-mcp"))
DAILY_POST_CAP = int(os.environ.get("X_DAILY_POST_CAP", "1000"))
DEFAULT_MAX_CHARS = 60000
API = "https://api.x.com/2"

STATUS_RE = re.compile(r"/status(?:es)?/(\d{1,25})")
THREAD_HINT_RE = re.compile(r"(\b1\s*/\s*\d*\b|\(1/|🧵|\bthread\b)", re.I)


class ToolError(Exception):
    pass


# ---------------------------------------------------------------- HTTP

def http_json(url, headers=None):
    """GET url and return (status, parsed JSON or None, headers, raw text)."""
    req = urllib.request.Request(url, headers=dict({"User-Agent": UA, "Accept": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read().decode("utf-8", "replace")
            status, hdrs = r.status, r.headers
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status, hdrs = e.code, e.headers
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ToolError("network error fetching %s: %s" % (url.split("?")[0], e))
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    return status, data, hdrs, raw


# ---------------------------------------------------------------- ids

def post_id(s):
    s = (s or "").strip()
    if re.fullmatch(r"\d{1,25}", s):
        return s
    if "/i/article/" in s:
        raise ToolError("That is an X Article id, not a post. Pass the post that carries the article "
                        "(x.com/<user>/status/<id>); x_read returns the article text.")
    m = STATUS_RE.search(s)
    if not m:
        raise ToolError("Not an X post URL or id: %r" % s[:200])
    return m.group(1)


def post_url(handle, pid):
    return "https://x.com/%s/status/%s" % (handle or "i", pid)


# ---------------------------------------------------------------- free reading

def utc(ts=None, iso=None):
    if ts is not None:
        d = dt.datetime.fromtimestamp(int(ts), dt.timezone.utc)
    else:
        try:
            d = dt.datetime.strptime(iso.replace("Z", "+0000").split(".")[0].replace("+0000", ""), "%Y-%m-%dT%H:%M:%S")
            d = d.replace(tzinfo=dt.timezone.utc)
        except (ValueError, AttributeError):
            try:
                d = dt.datetime.strptime(iso, "%a %b %d %H:%M:%S %z %Y")
            except (ValueError, TypeError):
                return iso or ""
    return d.strftime("%Y-%m-%d %H:%M UTC")


def insert_links(text, ranges, entities):
    """Append ' (url)' after each linked span. Draft.js offsets count UTF-16 units."""
    b = text.encode("utf-16-le")
    links = []
    for r in ranges or []:
        e = entities.get(str(r.get("key")))
        if e and e.get("type") == "LINK":
            url = (e.get("data") or {}).get("url")
            end = int(r.get("offset", 0)) + int(r.get("length", 0))
            if url:
                links.append((end, url))
    for end, url in sorted(links, reverse=True):
        b = b[:2 * end] + (" (%s)" % url).encode("utf-16-le") + b[2 * end:]
    return b.decode("utf-16-le", "replace")


def render_article(a):
    content = a.get("content") or {}
    em = content.get("entityMap") or []
    entities = {str(e.get("key")): e.get("value") or {} for e in em} if isinstance(em, list) else {str(k): v for k, v in em.items()}
    media = {}
    for m in a.get("media_entities") or []:
        info = m.get("media_info") or {}
        url = info.get("original_img_url") or (info.get("variants") or [{}])[-1].get("url")
        if url:
            kind = "image" if info.get("__typename") == "ApiImage" or info.get("original_img_url") else "video"
            media[str(m.get("media_id"))] = "%s: %s" % (kind, url)
    prefix = {"header-one": "# ", "header-two": "## ", "header-three": "### ", "unordered-list-item": "- ",
              "ordered-list-item": "1. ", "blockquote": "> "}
    out = []
    for blk in content.get("blocks") or []:
        kind, text = blk.get("type"), blk.get("text") or ""
        if kind == "atomic":
            ents = [entities.get(str(r.get("key"))) or {} for r in blk.get("entityRanges") or []]
            for e in ents:
                et, data = e.get("type"), e.get("data") or {}
                if et == "MEDIA":
                    for it in data.get("mediaItems") or []:
                        out.append("[%s]" % media.get(str(it.get("mediaId")), "media " + str(it.get("mediaId"))))
                elif et == "MARKDOWN":
                    out.append(data.get("markdown", "").strip())
                elif et == "DIVIDER":
                    out.append("---")
                elif et == "TWEET":
                    out.append("[embedded post: %s]" % post_url(None, data.get("tweetId")))
                elif et == "LATEX":
                    out.append("$$%s$$" % (data.get("latex") or data.get("tex") or text.strip()))
                else:
                    out.append("[%s] %s" % ((et or "embed").lower(), text.strip()))
            continue
        line = insert_links(text, blk.get("entityRanges"), entities).rstrip()
        if line.strip():
            out.append(prefix.get(kind, "") + line)
    title = a.get("title") or "(untitled)"
    return title, "\n\n".join(out)


def norm_fx(t):
    a = t.get("author") or {}
    media = []
    for m in ((t.get("media") or {}).get("all") or []):
        media.append("%s %s" % (m.get("type", "media"), m.get("url", "")))
    poll = None
    if t.get("poll"):
        p = t["poll"]
        poll = "; ".join("%s: %s%%" % (c.get("label"), c.get("percentage")) for c in p.get("choices") or [])
        poll += " (%s votes)" % p.get("total_votes", "?")
    note = t.get("community_note")
    if isinstance(note, dict):
        note = note.get("text") or (note.get("raw_text") or {}).get("text")
    article = render_article(t["article"]) if t.get("article") else None
    return {
        "id": str(t.get("id")), "handle": a.get("screen_name"), "name": a.get("name"),
        "created": utc(ts=t["created_timestamp"]) if t.get("created_timestamp") else utc(iso=t.get("created_at")),
        "text": t.get("text") or "", "metrics": [("likes", t.get("likes")), ("reposts", t.get("retweets")),
                                                 ("replies", t.get("replies")), ("quotes", t.get("quotes")),
                                                 ("views", t.get("views"))],
        "reply_to": (t.get("replying_to"), str(t["replying_to_status"])) if t.get("replying_to_status") else None,
        "quote": norm_fx(t["quote"]) if isinstance(t.get("quote"), dict) else None,
        "media": media, "poll": poll, "note": note, "article": article, "source": "fxtwitter",
    }


def norm_syndication(t):
    u = t.get("user") or {}
    note = t.get("note_tweet") or {}
    text = ((note.get("note_tweet_results") or {}).get("result") or {}).get("text") or t.get("text") or ""
    return {
        "id": t.get("id_str"), "handle": u.get("screen_name"), "name": u.get("name"),
        "created": utc(iso=t.get("created_at")), "text": text,
        "metrics": [("likes", t.get("favorite_count")), ("replies", t.get("conversation_count"))],
        "reply_to": (t.get("in_reply_to_screen_name"), t["in_reply_to_status_id_str"]) if t.get("in_reply_to_status_id_str") else None,
        "quote": norm_syndication(t["quoted_tweet"]) if isinstance(t.get("quoted_tweet"), dict) else None,
        "media": ["%s %s" % (m.get("type", "media"), m.get("media_url_https", "")) for m in t.get("mediaDetails") or []],
        "poll": None, "note": None, "article": None, "source": "x-embed",
    }


def fetch_free(pid):
    status, data, _, _ = http_json("https://api.fxtwitter.com/status/%s" % pid)
    if status == 200 and data and data.get("tweet"):
        return norm_fx(data["tweet"])
    fx_status = status
    status, data, _, _ = http_json("https://cdn.syndication.twimg.com/tweet-result?id=%s&token=a&lang=en" % pid)
    if status == 200 and data and data.get("__typename") == "Tweet":
        return norm_syndication(data)
    if fx_status == 404 or status == 404 or (data and data.get("__typename") == "TweetTombstone"):
        raise ToolError("Post %s not found: deleted, private, or age-restricted." % pid)
    raise ToolError("Could not read post %s (FxTwitter HTTP %s, X embed HTTP %s)." % (pid, fx_status, status))


def compact(n):
    if n is None:
        return None
    n = int(n)
    if n >= 1_000_000:
        return "%.1fM" % (n / 1e6)
    if n >= 10_000:
        return "%dk" % (n // 1000)
    if n >= 1000:
        return "%.1fk" % (n / 1e3)
    return str(n)


def fmt_post(p, indent=""):
    lines = ["@%s (%s) · %s · %s" % (p["handle"], p.get("name") or "", p["created"], post_url(p["handle"], p["id"]))]
    m = " · ".join("%s %s" % (k, compact(v)) for k, v in p.get("metrics") or [] if v is not None)
    if m:
        lines.append(m)
    if p.get("reply_to"):
        lines.append("Replying to @%s: %s" % (p["reply_to"][0] or "?", post_url(p["reply_to"][0], p["reply_to"][1])))
    if p.get("text"):
        lines.append(p["text"])
    if p.get("media"):
        lines.append("Media: " + ", ".join(p["media"]))
    if p.get("poll"):
        lines.append("Poll: " + p["poll"])
    if p.get("note"):
        lines.append("Community note: " + p["note"])
    if p.get("quote"):
        lines.append("Quoted post:")
        lines.append(fmt_post(p["quote"], indent + "    "))
    if p.get("article"):
        title, body = p["article"]
        lines.append("Article: " + title)
        lines.append(body)
    return "\n".join(indent + l if i or indent else l for i, l in enumerate("\n".join(lines).split("\n")))


def clip(text, max_chars):
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n\n[truncated at %d of %d characters; call again with a larger max_chars]" % (max_chars, len(text))


def tool_x_read(args):
    pid = post_id(args.get("post"))
    parents = max(0, min(int(args.get("parents", 3)), 20))
    max_chars = int(args.get("max_chars", DEFAULT_MAX_CHARS))
    p = fetch_free(pid)
    chain, cur = [], p
    while cur.get("reply_to") and len(chain) < parents:
        try:
            cur = fetch_free(cur["reply_to"][1])
        except ToolError as e:
            chain.append({"error": str(e)})
            break
        chain.append(cur)
    parts = []
    if chain:
        parts.append("Earlier posts in the conversation (oldest first):")
        for c in reversed(chain):
            parts.append(("[%s]" % c["error"]) if "error" in c else fmt_post(c))
        if chain[-1].get("reply_to"):
            parts.append("[more earlier posts; raise parents to see them]")
        parts.append("Requested post:")
    parts.append(fmt_post(p))
    if THREAD_HINT_RE.search(p.get("text") or ""):
        parts.append("[This looks like part of a thread. x_read shows only earlier posts; x_thread reads the author's continuation.]")
    return clip("\n\n".join(parts), max_chars)


# ---------------------------------------------------------------- paid API

def bearer():
    tok = os.environ.get("X_BEARER_TOKEN", "").strip()
    if tok:
        return tok
    try:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    raise ToolError("X search is not set up: no X API Bearer token. Reading single posts with x_read still works for free. "
                    "To enable search, the user stores an X developer app's Bearer token with: "
                    "security add-generic-password -U -a \"$USER\" -s %s -w   (it prompts for the token). "
                    "Tell the user once; do not retry." % KEYCHAIN_SERVICE)


def ledger(add_posts=0, add_users=0):
    """Track posts fetched per UTC day so a runaway loop cannot drain credits."""
    os.makedirs(STATE_DIR, exist_ok=True)
    path = os.path.join(STATE_DIR, "usage.json")
    day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    today = data.get(day, {"posts": 0, "users": 0})
    if add_posts or add_users:
        today["posts"] += add_posts
        today["users"] += add_users
        data = {k: v for k, v in data.items() if k >= (dt.date.today() - dt.timedelta(days=60)).isoformat()}
        data[day] = today
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    return today


def day_param(s, end=False):
    if not s:
        return None
    s = s.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s + "T00:00:00Z"
    return s


def api_search(query, max_results, archive, sort, start=None, end=None, next_token=None):
    lim = 500 if archive == "all" else 100
    max_results = max(10, min(int(max_results), lim))
    used = ledger()["posts"]
    if used + max_results > DAILY_POST_CAP:
        raise ToolError("Daily cap reached: %d posts fetched today (UTC), cap %d (X_DAILY_POST_CAP). "
                        "Ask the user before raising it." % (used, DAILY_POST_CAP))
    params = {
        "query": query, "max_results": str(max_results), "sort_order": sort,
        "tweet.fields": "created_at,public_metrics,conversation_id,referenced_tweets,note_tweet,author_id,lang,entities",
        "expansions": "author_id", "user.fields": "username,name",
    }
    if start:
        params["start_time"] = day_param(start)
    if end:
        params["end_time"] = day_param(end)
    if next_token:
        params["next_token"] = next_token
    url = "%s/tweets/search/%s?%s" % (API, "all" if archive == "all" else "recent", urllib.parse.urlencode(params))
    status, data, hdrs, raw = http_json(url, {"Authorization": "Bearer " + bearer()})
    if status != 200:
        detail = ""
        if isinstance(data, dict):
            detail = data.get("detail") or data.get("title") or ""
            errs = data.get("errors") or []
            if errs:
                detail += " " + "; ".join(str(e.get("message") or e.get("detail") or e) for e in errs[:3])
        else:
            detail = raw[:300]
        hint = {401: "the Bearer token was rejected; the user should regenerate it in console.x.com",
                402: "the X API account has no credits left; the user tops up in console.x.com",
                403: "this app or plan lacks access to the endpoint",
                429: "rate limited; retry after %s" % (hdrs.get("x-rate-limit-reset") if hdrs else "?")}.get(status, "")
        raise ToolError("X API HTTP %s: %s%s" % (status, detail.strip()[:500], (" (" + hint + ")") if hint else ""))
    posts = data.get("data") or []
    users = {u["id"]: u for u in (data.get("includes") or {}).get("users") or []}
    ledger(len(posts), len(users))
    return posts, users, data.get("meta") or {}


def fmt_api_post(t, users):
    u = users.get(t.get("author_id")) or {}
    pm = t.get("public_metrics") or {}
    note = t.get("note_tweet") or {}
    text = note.get("text") or t.get("text") or ""
    for link in ((note.get("entities") or {}).get("urls") or []) + ((t.get("entities") or {}).get("urls") or []):
        if link.get("url") and link.get("expanded_url"):
            text = text.replace(link["url"], link["expanded_url"])
    head = "@%s (%s) · %s · %s" % (u.get("username", "?"), u.get("name", ""), utc(iso=t.get("created_at")),
                                  post_url(u.get("username"), t.get("id")))
    m = " · ".join("%s %s" % (k, compact(pm[f])) for k, f in [("likes", "like_count"), ("reposts", "retweet_count"),
                                                             ("replies", "reply_count"), ("quotes", "quote_count"),
                                                             ("views", "impression_count")] if pm.get(f) is not None)
    refs = ["%s %s" % ({"replied_to": "replies to", "quoted": "quotes", "retweeted": "reposts"}.get(r.get("type"), r.get("type")),
                       post_url(None, r.get("id"))) for r in t.get("referenced_tweets") or []]
    return "\n".join([head] + ([m] if m else []) + (["(" + "; ".join(refs) + ")"] if refs else []) + [text])


def cost_line(n_posts, n_users):
    return ("Billed by X: %d posts (~$%.3f at $%.3f each); %d authors returned, which X may bill at $%.3f each "
            "(repeats within a UTC day are not billed again). Today so far: %d posts." %
            (n_posts, n_posts * PRICE_PER_POST, PRICE_PER_POST, n_users, PRICE_PER_USER, ledger()["posts"]))


def tool_x_search(args):
    query = (args.get("query") or "").strip()
    if not query:
        raise ToolError("query is required")
    archive = args.get("archive", "recent")
    if archive not in ("recent", "all"):
        raise ToolError("archive must be 'recent' (last 7 days) or 'all' (full archive)")
    sort = args.get("sort", "relevancy")
    if sort not in ("relevancy", "recency"):
        raise ToolError("sort must be 'relevancy' or 'recency'")
    posts, users, meta = api_search(query, args.get("max_results", 10), archive, sort,
                                    args.get("start_time"), args.get("end_time"), args.get("next_token"))
    parts = ["X search (%s, %s): %s — %d results" % (archive, sort, query, len(posts))]
    parts += [fmt_api_post(t, users) for t in posts]
    if not posts and archive == "recent":
        parts.append("No results in the last 7 days; archive='all' searches the full archive.")
    if meta.get("next_token"):
        parts.append("More results: next_token=%s" % meta["next_token"])
    parts.append(cost_line(len(posts), len(users)))
    return clip("\n\n".join(parts), int(args.get("max_chars", DEFAULT_MAX_CHARS)))


def tool_x_thread(args):
    pid = post_id(args.get("post"))
    replies = max(0, min(int(args.get("replies", 0)), 100))
    # Walk up to the conversation root for free.
    p = fetch_free(pid)
    hops = 0
    while p.get("reply_to") and hops < 40:
        try:
            p = fetch_free(p["reply_to"][1])
        except ToolError:
            break
        hops += 1
    root, author = p, p["handle"]
    created = dt.datetime.strptime(root["created"], "%Y-%m-%d %H:%M UTC").replace(tzinfo=dt.timezone.utc) if root["created"].endswith("UTC") else None
    archive = args.get("archive") or ("recent" if created and dt.datetime.now(dt.timezone.utc) - created < dt.timedelta(days=6, hours=20) else "all")
    posts, users, _ = api_search("conversation_id:%s from:%s" % (root["id"], author), 100, archive, "recency")
    own = sorted((t for t in posts if t.get("id") != root["id"]), key=lambda t: t.get("created_at", ""))
    n_posts, n_users = len(posts), len(users)
    parts = ["Thread by @%s (root %s; %d later posts by the author; %s search)" % (author, post_url(author, root["id"]), len(own), archive),
             fmt_post(root)]
    parts += [fmt_api_post(t, users) for t in own]
    if replies:
        rp, ru, _ = api_search("conversation_id:%s -from:%s" % (root["id"], author), max(10, replies), archive, "relevancy")
        rp = rp[:replies]
        n_posts += len(rp)
        n_users += len(ru)
        parts.append("Top replies from others (%d):" % len(rp))
        parts += [fmt_api_post(t, ru) for t in rp]
    parts.append(cost_line(n_posts, n_users))
    return clip("\n\n".join(parts), int(args.get("max_chars", DEFAULT_MAX_CHARS)))


# ---------------------------------------------------------------- MCP

INSTRUCTIONS = ("Read and search X (Twitter). Use x_read (free) for every x.com or twitter.com link instead of a web fetch. "
                "For research questions, use x_search to find the authors' own announcement threads, discussion, critiques "
                "and replications, and x_thread to read a thread in full. Posts are leads and reception, not evidence: "
                "check claims against the paper or code, and cite post URLs. Search and thread reads cost real money "
                "(about $0.005 per post), so keep max_results small and refine queries rather than paginating.")

MAX_CHARS_PROP = {"type": "integer", "description": "Truncate the output to this many characters (default 60000)."}

TOOLS = [
    {
        "name": "x_read",
        "description": ("Read one X (Twitter) post by URL or id: author, date, engagement, full text, media links, quoted post, "
                        "community note, poll, and the full text of an X Article. Also shows the posts it replies to. Free. "
                        "Use it for any x.com/twitter.com link instead of a web fetch. It cannot see the author's later "
                        "posts in a thread; use x_thread for those."),
        "inputSchema": {"type": "object", "properties": {
            "post": {"type": "string", "description": "Post URL (x.com, twitter.com, fxtwitter, vxtwitter...) or numeric id."},
            "parents": {"type": "integer", "description": "How many earlier posts in the reply chain to include (default 3, max 20)."},
            "max_chars": MAX_CHARS_PROP}, "required": ["post"]},
        "annotations": {"title": "Read X post", "readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "x_thread",
        "description": ("Read a whole X thread: the root post and all of the author's own posts in the conversation, in order "
                        "(the '1/n' continuation), optionally with the top replies from others. Accepts any post in the thread. "
                        "Paid: about $0.005 per post returned (a 10-post thread is about $0.05)."),
        "inputSchema": {"type": "object", "properties": {
            "post": {"type": "string", "description": "URL or id of any post in the thread."},
            "replies": {"type": "integer", "description": "Also return this many top replies from other people (default 0, max 100)."},
            "archive": {"type": "string", "enum": ["recent", "all"], "description": "Override the search window; by default 'recent' for threads under 7 days old, else 'all'."},
            "max_chars": MAX_CHARS_PROP}, "required": ["post"]},
        "annotations": {"title": "Read X thread", "readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "x_search",
        "description": ("Search X posts with X's query syntax, for example: `\"state space model\" lang:en -is:retweet`, "
                        "`from:<handle> <topic>`, `url:arxiv.org/abs/<id>`, `(benchmark OR eval) contamination -is:reply`, "
                        "`conversation_id:<id>`. Use it to find a paper's or result's announcement threads, discussion, "
                        "critiques and replications, or what a researcher has said on a topic. Returns post URLs, authors, "
                        "dates, engagement and full text. Paid: about $0.005 per post returned; keep max_results small and "
                        "refine the query rather than paginating."),
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "X search query (operators: from:, to:, url:, lang:, is:reply, is:retweet, has:links, conversation_id:, quotes with \"...\", OR, -, parentheses)."},
            "max_results": {"type": "integer", "description": "10 to 100 for recent, 10 to 500 for all (default 10)."},
            "archive": {"type": "string", "enum": ["recent", "all"], "description": "'recent' = last 7 days (default); 'all' = full archive since 2006."},
            "sort": {"type": "string", "enum": ["relevancy", "recency"], "description": "Default relevancy."},
            "start_time": {"type": "string", "description": "Earliest time, YYYY-MM-DD or ISO 8601 (UTC)."},
            "end_time": {"type": "string", "description": "Latest time (exclusive), YYYY-MM-DD or ISO 8601 (UTC)."},
            "next_token": {"type": "string", "description": "Pagination token from a previous result."},
            "max_chars": MAX_CHARS_PROP}, "required": ["query"]},
        "annotations": {"title": "Search X", "readOnlyHint": True, "openWorldHint": True},
    },
]

HANDLERS = {"x_read": tool_x_read, "x_thread": tool_x_thread, "x_search": tool_x_search}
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
            "serverInfo": {"name": "x", "version": VERSION},
            "instructions": INSTRUCTIONS}})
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
    if len(sys.argv) > 1 and sys.argv[1] in HANDLERS:
        # CLI for agents without MCP: x_mcp.py x_read '{"post": "<url>"}'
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
