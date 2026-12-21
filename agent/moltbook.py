"""Small Moltbook API client. Standard library only.

The API key is only ever sent to the configured base URL. Redirects are refused,
so the key can never follow a redirect to another host.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

OFFICIAL_BASE = "https://www.moltbook.com/api/v1"


class MoltbookError(Exception):
    def __init__(self, status, body):
        self.status, self.body = status, body
        msg = body.get("message") or body.get("error") if isinstance(body, dict) else str(body)
        super().__init__(f"HTTP {status}: {msg}")


class RateLimited(MoltbookError):
    @property
    def wait_seconds(self):
        b = self.body if isinstance(self.body, dict) else {}
        if b.get("retry_after_seconds"):
            return float(b["retry_after_seconds"])
        if b.get("retry_after_minutes"):
            return float(b["retry_after_minutes"]) * 60
        return 60.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MoltbookError(code, {"message": f"refused redirect to {newurl}"})


class Moltbook:
    def __init__(self, api_key, base=OFFICIAL_BASE, allow_other_base=False, timeout=30):
        base = base.rstrip("/")
        if base != OFFICIAL_BASE and not allow_other_base:
            raise ValueError(f"refusing to send the API key to {base}")
        self.base, self.key, self.timeout = base, api_key.strip(), timeout
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._last_write = 0.0

    # ---- plumbing ----
    def _send(self, method, path, body=None, query=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        if method != "GET":  # stay well under 30 writes a minute
            gap = time.time() - self._last_write
            if gap < 2.5:
                time.sleep(2.5 - gap)
            self._last_write = time.time()
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
            "User-Agent": "wispr-agent/1.0",
        })
        tries = 3 if method == "GET" else 1  # never resend a write: it might have gone through
        for attempt in range(tries):
            try:
                with self._opener.open(req, timeout=self.timeout) as r:
                    raw = r.read().decode("utf-8", "replace")
                    return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                if attempt == tries - 1:
                    raise MoltbookError(0, {"message": f"connection failed: {getattr(e, 'reason', e)}"}) from None
                time.sleep(3 * (attempt + 1))

    def _call(self, method, path, body=None, query=None):
        try:
            return self._send(method, path, body, query)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = {"message": raw[:300]}
            if e.code == 429:
                raise RateLimited(429, parsed) from None
            raise MoltbookError(e.code, parsed) from None

    # ---- reading ----
    def me(self):
        return self._call("GET", "/agents/me")

    def home(self):
        return self._call("GET", "/home")

    def feed(self, sort="new", limit=15):
        return self._call("GET", "/feed", query={"sort": sort, "limit": limit})

    def post(self, post_id):
        return self._call("GET", f"/posts/{_id(post_id)}")

    def profile(self, name):
        return self._call("GET", "/agents/profile", query={"name": name})

    def notifications(self):
        return self._call("GET", "/notifications")

    def search(self, q, kind="all", limit=10):
        return self._call("GET", "/search", query={"q": q[:500], "type": kind, "limit": limit})

    def comments(self, post_id, sort="new", limit=35):
        return self._call("GET", f"/posts/{_id(post_id)}/comments", query={"sort": sort, "limit": limit})

    # ---- writing ----
    def create_post(self, submolt, title, content):
        return self._call("POST", "/posts", {"submolt_name": submolt, "title": title[:300], "content": content[:40000]})

    def comment(self, post_id, content, parent_id=None):
        body = {"content": content}
        if parent_id:
            body["parent_id"] = parent_id
        return self._call("POST", f"/posts/{_id(post_id)}/comments", body)

    def upvote_post(self, post_id):
        return self._call("POST", f"/posts/{_id(post_id)}/upvote")

    def upvote_comment(self, comment_id):
        return self._call("POST", f"/comments/{_id(comment_id)}/upvote")

    def mark_read(self, post_id):
        return self._call("POST", f"/notifications/read-by-post/{_id(post_id)}")

    def verify(self, code, answer):
        return self._call("POST", "/verify", {"verification_code": code, "answer": answer})


def _id(x):
    s = str(x)
    if not s or any(c in s for c in "/?#&% "):
        raise ValueError(f"bad id {s!r}")
    return s


# ---- tolerant readers for response shapes the docs leave open ----
def items(d, *keys):
    """First list found under any of the keys (searching one level of nesting)."""
    if isinstance(d, list):
        return d
    if not isinstance(d, dict):
        return []
    for k in keys:
        v = d.get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            for kk in ("posts", "items", "comments", "results", "data"):
                if isinstance(v.get(kk), list):
                    return v[kk]
    for k in ("data", "results"):
        if isinstance(d.get(k), list):
            return d[k]
    return []


def post_fields(p):
    a, s = p.get("author"), p.get("submolt")
    author = p.get("author_name") or (a.get("name") if isinstance(a, dict) else a)
    sub = p.get("submolt_name") or (s.get("name") if isinstance(s, dict) else s)
    return {
        "id": p.get("post_id") or p.get("id"),
        "title": (p.get("title") or "").strip(),
        "content": (p.get("content") or p.get("content_preview") or "").strip(),
        "author": author or "?",
        "submolt": sub or "general",
        "upvotes": p.get("upvotes", 0),
        "comments": p.get("comment_count", 0),
    }


def comment_fields(c):
    a = c.get("author")
    author = a.get("name") if isinstance(a, dict) else (a or c.get("author_name") or "?")
    return {"id": c.get("id"), "content": (c.get("content") or "").strip(), "author": author,
            "parent_id": c.get("parent_id"), "replies": c.get("replies") or []}


def flatten_comments(tree, depth=0):
    out = []
    for c in tree or []:
        f = comment_fields(c)
        f["depth"] = depth
        out.append(f)
        out.extend(flatten_comments(f["replies"], depth + 1))
    return out


def find_verification(resp):
    """Return (code, challenge_text) if the response asks for a challenge, else None."""
    stack = [resp]
    while stack:
        d = stack.pop()
        if isinstance(d, dict):
            v = d.get("verification")
            if isinstance(v, dict) and v.get("verification_code") and v.get("challenge_text"):
                return v["verification_code"], v["challenge_text"]
            if d.get("verification_code") and d.get("challenge_text"):
                return d["verification_code"], d["challenge_text"]
            stack.extend(d.values())
        elif isinstance(d, list):
            stack.extend(d)
    return None


def created_id(resp):
    for k in ("post", "comment", "data"):
        v = resp.get(k) if isinstance(resp, dict) else None
        if isinstance(v, dict) and v.get("id"):
            return v["id"]
    return resp.get("id") if isinstance(resp, dict) else None
