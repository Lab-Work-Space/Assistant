"""Self-change PR client (TASK-088, spec 3.0, 5.4, 5.5): constants, pure helpers, host REST client.

Only status codes and endpoint labels are logged; never tokens or response bodies.
"""
import asyncio
import datetime as dt
import json
import logging
import re
import unicodedata
import urllib.error
import urllib.request

from core.code.git import BRANCH_RE, FORK_OWNER, UPSTREAM

log = logging.getLogger("core.code.selfpr")

BOT = FORK_OWNER
BASE = "master"
API = "https://api.github.com"
TIMEOUT, CAP = 20, 1 << 20
BODY_CAP = 12000
EXPIRY_HEADER = "github-authentication-token-expiration"
EXPIRY_DAYS = 14

_REPO = "%s/repos/%s/%s" % (API, *UPSTREAM)
_FORK = "%s/repos/%s/%s" % (API, FORK_OWNER, UPSTREAM[1])
_URL_RE = re.compile(r"https://github\.com/%s/%s/pull/([1-9][0-9]{0,9})" % UPSTREAM)
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_CODE_RE = re.compile(r"CT-[A-Z]{2,4}-[0-9]{4,}")
MARKER_RE = re.compile(r"^<!-- employee-self v1 code=(CT-[A-Z]{2,4}-[0-9]{4,}) run=([1-9][0-9]{0,5}) taint=(clean|tainted) head=([0-9a-f]{40}) -->$")


class SelfPrError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code  # always matches service._TOKEN [a-z_]{1,40}


def map_status(status, headers):
    """Error token for a non-success status (spec 5.4 table)."""
    if status == 401:
        return "self_pr_auth"
    if status == 403:
        return "self_pr_rate" if headers.get("x-ratelimit-remaining") == "0" else "self_pr_forbidden"
    if status == 404:
        return "self_pr_not_found"
    if status == 422:
        return "self_pr_invalid"
    return "self_pr_unavailable"  # 3xx (never followed), 5xx, anything else


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # urllib then raises HTTPError(3xx); the caller maps it to self_pr_unavailable


def urllib_opener(method, url, headers, data, timeout):
    """Default transport: (status, lowercase headers, body bytes capped at CAP+1). Raises on network failure."""
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in headers.items():
        (req.add_unredirected_header if k == "Authorization" else req.add_header)(k, v)
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(CAP + 1)
    except urllib.error.HTTPError as e:
        try:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read(CAP + 1)
        finally:
            e.close()


# ---- pure helpers
def clean(text, n):
    t = "".join(c for c in str(text) if unicodedata.category(c) not in ("Cc", "Cf") or c in " \t\n")
    return " ".join(t.split())[:n]


_PII = ((re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"), (re.compile(r"(?<!\d)\d{13}(?!\d)"), "<id>"),
        (re.compile(r"(?<![\w.-])\+?(?:\d[ -]?){9,14}\d(?![\w-])"), "<phone>"), (re.compile(r"/(?:Users|home)/[^/\s]+"), "/<home>"))


def mask_pii(text):
    """Public repo: email, 13-digit national ID, phone (9+ digits) and home paths (G1T088-08). shortcut: any 10+ digit run is masked as a phone."""
    t = str(text)
    for rx, sub in _PII:
        t = rx.sub(sub, t)
    return t


def path_span(p):
    """S3 changed path: Cc/Cf and backticks removed, markdown escaped, in a code span (G1T088-16)."""
    t = "".join(c for c in str(p) if unicodedata.category(c) not in ("Cc", "Cf") and c != "`")
    return "`" + re.sub(r"([\\*_\[\]()<>|~@])", r"\\\1", t) + "`"


def neutralise(text):
    """Worker text must not hide content or forge the host marker (G1T088-16, spec 5.5)."""
    t = re.sub("employee-self", "employee_self", str(text), flags=re.I)
    return t.replace("<!--", "< !--").replace("-->", "-- >")


def marker(code, run, tainted, head):
    if not (isinstance(code, str) and _CODE_RE.fullmatch(code) and type(run) is int and 1 <= run <= 999999
            and isinstance(head, str) and _SHA_RE.fullmatch(head)):
        raise ValueError("marker")
    return "<!-- employee-self v1 code=%s run=%d taint=%s head=%s -->" % (code, run, "tainted" if tainted else "clean", head)


def body_with_marker(text, code, run, tainted, head, cap=BODY_CAP):
    """Neutralised text capped, then the marker as the last line."""
    return neutralise(text)[:cap] + "\n\n" + marker(code, run, tainted, head)


def expiry_days(headers, now):
    """Whole days until the token expires from the response header, or None."""
    try:
        exp = dt.datetime.strptime(headers[EXPIRY_HEADER], "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=dt.timezone.utc)
    except (KeyError, ValueError, TypeError):
        return None
    return (exp - now).days


def trusted_app(user, slug, bot_id):
    """Trust key: App login plus pinned numeric id (security re-check 2a). Fails closed if config is missing."""
    if not (isinstance(slug, str) and slug and type(bot_id) is int and bot_id > 0 and isinstance(user, dict)):
        return False
    return user.get("login") == slug + "[bot]" and user.get("type") == "Bot" and user.get("id") == bot_id


def _num(n):
    if type(n) is not int or not 1 <= n <= 9999999999:
        raise SelfPrError("self_pr_invalid")
    return n


def _own(p):
    if not isinstance(p, dict):
        raise SelfPrError("self_pr_unavailable")
    u = p.get("user")
    if not isinstance(u, dict) or u.get("login") != BOT:  # exact, case-sensitive (G1T088-06)
        raise SelfPrError("self_pr_foreign")
    return p


class SelfPR:
    """Token A (SELF_FORK_TOKEN) is used only for the fork branch delete; token C (SELF_PR_TOKEN) for everything else."""

    def __init__(self, fork_token, pr_token, *, opener=urllib_opener):
        self._tok = {"fork": fork_token, "pr": pr_token}
        self._open = opener
        self._exp = {}  # which -> days left, from the last response

    def expiring(self, now):
        return sorted(k for k, d in self._exp.items() if d is not None and d <= EXPIRY_DAYS)

    def _do(self, which, method, url, headers, data):
        hdr = {"Authorization": "Bearer " + self._tok[which], "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "employee-selfpr"}
        if data is not None:
            hdr["Content-Type"] = "application/json"
        return self._open(method, url, hdr, data, TIMEOUT)

    async def _call(self, label, which, method, url, ok, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        try:
            status, h, raw = await asyncio.to_thread(self._do, which, method, url, {}, data)
        except Exception as e:  # timeout, DNS, TLS: no message (it could echo a URL or token)
            log.warning("code.self_pr %s error=%s", label, type(e).__name__)
            raise SelfPrError("self_pr_unavailable") from None
        log.info("code.self_pr %s status=%s", label, status)
        h = {str(k).lower(): v for k, v in (h or {}).items()}
        if EXPIRY_HEADER in h:
            self._exp[which] = expiry_days(h, dt.datetime.now(dt.timezone.utc))
        if status not in ok:
            raise SelfPrError(map_status(status, h) if not 200 <= status < 300 else "self_pr_unavailable")
        if len(raw) > CAP:
            raise SelfPrError("self_pr_unavailable")
        if status == 204:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise SelfPrError("self_pr_unavailable") from None

    async def _pr(self, label, method, path, ok=(200,), payload=None):
        return _own(await self._call(label, "pr", method, _REPO + path, ok, payload))

    async def _list(self, label, path):
        r = await self._call(label, "pr", "GET", _REPO + path, (200,))
        if not isinstance(r, list):
            raise SelfPrError("self_pr_unavailable")
        return r

    @staticmethod
    def _branch(b):
        if not isinstance(b, str) or len(b) > 80 or not BRANCH_RE.fullmatch(b):
            raise SelfPrError("self_pr_invalid")
        return b

    async def find(self, branch):
        """The open PR for the branch (dict) or None; any foreign author raises self_pr_foreign."""
        b = self._branch(branch)
        r = await self._list("find", "/pulls?head=%s:%s&state=open&per_page=5" % (FORK_OWNER, b))
        for p in r:
            _own(p)
        return r[0] if r else None

    async def create(self, title, branch, body, pushed_sha):
        """Open the PR. Returns (number, html_url). 422 runs find once more (spec 5.4)."""
        b = self._branch(branch)
        payload = {"title": "[AI] " + clean(title, 72), "head": "%s:%s" % (FORK_OWNER, b), "base": BASE, "body": body,
                   "draft": False, "maintainer_can_modify": False}
        try:
            p = await self._pr("create", "POST", "/pulls", (201,), payload)
        except SelfPrError as e:
            if e.code != "self_pr_invalid":
                raise
            p = await self.find(b)
            if p is None:
                raise
        m = _URL_RE.fullmatch(str(p.get("html_url"))) if isinstance(p.get("html_url"), str) else None
        if not m or int(m.group(1)) != p.get("number"):
            raise SelfPrError("self_pr_unavailable")
        head = p.get("head") if isinstance(p.get("head"), dict) else {}
        repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
        if head.get("sha") != pushed_sha or repo.get("full_name") != "%s/%s" % (FORK_OWNER, UPSTREAM[1]):
            raise SelfPrError("self_head_moved")
        return p["number"], p["html_url"]

    async def read(self, n):
        return await self._pr("read", "GET", "/pulls/%d" % _num(n))

    async def update_body(self, n, body):
        await self.read(n)  # author check first: nothing is PATCHed on a foreign PR
        await self._pr("update", "PATCH", "/pulls/%d" % n, payload={"body": body})

    async def close(self, n):
        """Closes the PR; returns the state the API reports ('closed' expected)."""
        await self.read(n)
        return (await self._pr("close", "PATCH", "/pulls/%d" % n, payload={"state": "closed"})).get("state")

    async def comments(self, n):
        """Issue comments then review comments, minus the classifier's own (they start '<!-- self-classify')."""
        n = _num(n)
        out = await self._list("comments", "/issues/%d/comments?per_page=100" % n)
        out += await self._list("review_comments", "/pulls/%d/comments?per_page=100" % n)
        return [c for c in out if not (isinstance(c, dict) and str(c.get("body") or "").startswith("<!-- self-classify"))]

    async def files(self, n):
        return await self._list("files", "/pulls/%d/files?per_page=100" % _num(n))

    async def compare(self, base_sha, head_sha):
        if not (isinstance(base_sha, str) and isinstance(head_sha, str) and _SHA_RE.fullmatch(base_sha) and _SHA_RE.fullmatch(head_sha)):
            raise SelfPrError("self_pr_invalid")
        r = await self._call("compare", "pr", "GET", "%s/compare/%s...%s" % (_REPO, base_sha, head_sha), (200,))
        return r.get("status") if isinstance(r, dict) else None

    async def merge_upstream(self):
        """Fork sync with token A (spec 3.2); anything but 200 raises."""
        await self._call("merge_upstream", "fork", "POST", _FORK + "/merge-upstream", (200,), {"branch": BASE})

    async def delete_branch(self, branch):
        """Token A against the fork (not upstream); REST because push_argv refuses delete refspecs."""
        b = self._branch(branch)
        await self._call("delete_branch", "fork", "DELETE", "%s/git/refs/heads/%s" % (_FORK, b), (204,))
