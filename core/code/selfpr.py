"""Self-change PR client (TASK-088, spec 3.0, 5.4, 5.5): constants, pure helpers, host REST client.

Only status codes and endpoint labels are logged; never tokens or response bodies.
"""
import asyncio
import base64
import datetime as dt
import json
import logging
import os
import re
import stat
import tomllib
import unicodedata
import urllib.error
import urllib.request

from core.code.git import BRANCH_RE, FORK_OWNER, UPSTREAM
from core.functions.logs.masking import mask_secrets

log = logging.getLogger("core.code.selfpr")

BOT = FORK_OWNER
BASE = "master"
API = "https://api.github.com"
TIMEOUT, CAP = 20, 1 << 20
BODY_CAP = 12000
EXPIRY_HEADER = "github-authentication-token-expiration"
EXPIRY_DAYS = 14
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")  # author_association of review text the worker may read (G060-07)
REVIEW_CAP = 20 * 1024
MANIFEST_CAP = 65536
CLASSIFY = "<!-- self-classify"
# Deployer status file (OQ-1, T88-34): one contract, mirrored from deploy/autodeploy.py (a test asserts they match). Never deploy.jsonl.
STATUS_PATH = "/var/lib/employee-deploy-status/deploy-status.json"
STATUS_RE = {"sha": r"^[0-9a-f]{40}$", "outcome": r"^(deployed|rolled_back|paused|failed)$", "reason": r"^[a-z_]{1,40}$",
             "ts": r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"}
STATUS_CAP = 4096

_REPO = "%s/repos/%s/%s" % (API, *UPSTREAM)
_FORK = "%s/repos/%s/%s" % (API, FORK_OWNER, UPSTREAM[1])
_URL_RE = re.compile(r"https://github\.com/%s/%s/pull/([1-9][0-9]{0,9})" % UPSTREAM)
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_CODE_RE = re.compile(r"CT-[A-Z]{2,4}-[0-9]{4,}")
_FIX_TEST_RE = re.compile(r"tests/fixes/test_fg[1-9][0-9]{0,8}_[1-9][0-9]?\.py")
_VERDICT_RE = re.compile(r"verdict=(auto|founder|pending) head=([0-9a-f]{40}) reasons=([a-z_]+(,[a-z_]+)*|none)")
ZONE_RE = re.compile(r"tools/self/([a-z][a-z0-9]{1,15})/(manifest\.toml|tool\.py|cases\.json)")  # no IGNORECASE (G1T088-17c)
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


# \u200b: prompts.clean breaks "@" with a zero-width space before the PR body is masked (G2T088-01)
_PII = ((re.compile(r"[\w.+-]+@\u200b?[\w-]+(?:\.[\w-]+)+"), "<email>"), (re.compile(r"(?<!\d)\d{13}(?!\d)"), "<id>"),
        (re.compile(r"(?<![\w.-])\+?(?:\d[ -]?){9,14}\d(?![\w-])"), "<phone>"), (re.compile(r"/(?:Users|home)/[^/\s]+"), "/<home>"))


_ISO = re.compile(r"(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?: (?:[01]?\d|2[0-3]))?")  # an ISO date (and its hour) is not a phone (G2T088-05)
_BR_DIGITS = re.compile(r"(?:\d-?){9,}")


def phone_in_branch(b):
    """G2T088-08: the goal slug joins words with "-", which the phone lookbehind skips; any 9+ digit run after the code prefix counts."""
    return bool(_BR_DIGITS.search(str(b).split("-", 3)[-1]))


def mask_pii(text):
    """Public repo: email, 13-digit national ID, phone (9+ digits) and home paths (G1T088-08). shortcut: any 10+ digit run is masked as a phone."""
    t = str(text)
    for rx, sub in _PII:
        t = rx.sub((lambda m: m.group(0) if _ISO.fullmatch(m.group(0)) else sub) if sub == "<phone>" else sub, t)
    return t


DISCORD_ID = re.compile(r"<(?:@[!&]?|#)\d+>|(?<!\d)\d{17,20}(?!\d)")


def mask_ids(t):
    """Discord mentions, channel links and bare snowflakes (17-20 digits) -> [id] (G1T089-05)."""
    return DISCORD_ID.sub("[id]", str(t))


def mask_gap(t, n):
    """Gap text for storage and goals: secrets first (a token cut mid-way would escape), then ids and PII, cut last (N3)."""
    return mask_pii(mask_ids(mask_secrets(clean(t or "", 4 * n))))[:n]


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


def marker2_fix(code, run, head, test_path):
    """TASK-099 spec 9.2: only for a clean run with both accepts for `head`; .github/scripts/self_classify.py reads it."""
    marker(code, run, False, head)  # the same checks of code, run and head
    if not (isinstance(test_path, str) and _FIX_TEST_RE.fullmatch(test_path)):
        raise ValueError("marker")
    return ("<!-- employee-self v2 kind=fix code=%s run=%d taint=clean head=%s test=%s qa=accept sec=accept -->"
            % (code, run, head, test_path))


def marker2_revert(code, head, of):
    marker(code, 1, False, head)
    if not (isinstance(of, str) and _SHA_RE.fullmatch(of)):
        raise ValueError("marker")
    return "<!-- employee-self v2 kind=revert code=%s run=1 taint=clean head=%s of=%s -->" % (code, head, of)


def body_with_line(text, line, cap=BODY_CAP):
    """Neutralised text capped, then the marker as the last line."""
    return neutralise(text)[:cap] + "\n\n" + line


def body_with_marker(text, code, run, tainted, head, cap=BODY_CAP):
    return body_with_line(text, marker(code, run, tainted, head), cap)


def expiry_days(headers, now):
    """Whole days until the token expires from the response header, or None."""
    try:  # GitHub sends "... UTC" or a numeric offset, depending on the token (G2T093-01)
        exp = dt.datetime.strptime(headers[EXPIRY_HEADER].replace("UTC", "+0000"), "%Y-%m-%d %H:%M:%S %z")
    except KeyError:
        return None
    except (AttributeError, ValueError, TypeError):
        log.warning("token expiry header not understood")
        return None
    return (exp - now).days


def trusted_app(user, slug, bot_id):
    """Trust key: App login plus pinned numeric id (security re-check 2a). Fails closed if config is missing."""
    if not (isinstance(slug, str) and slug and type(bot_id) is int and bot_id > 0 and isinstance(user, dict)):
        return False
    return user.get("login") == slug + "[bot]" and user.get("type") == "Bot" and user.get("id") == bot_id


def verdict_of(c, slug, bot_id):
    """(verdict, head, reasons) from a trusted classifier comment (spec 3.5c), else None. Login, type and int id must all match."""
    if not isinstance(c, dict) or not trusted_app(c.get("user"), slug, bot_id) or not isinstance(c.get("body"), str):
        return None
    lines = c["body"].split("\n")
    m = _VERDICT_RE.fullmatch(lines[1]) if len(lines) > 1 and lines[0] == "<!-- self-classify v1 -->" else None
    return m.group(1, 2, 3) if m else None


def approved_by(reviews, slug, bot_id, sha):
    """True when a non-dismissed APPROVED review by the classifier App is on exactly `sha`."""
    return any(isinstance(r, dict) and r.get("state") == "APPROVED" and r.get("commit_id") == sha and trusted_app(r.get("user"), slug, bot_id)
               for r in reviews)


def trusted_comments(items):
    """Comments by OWNER/MEMBER/COLLABORATOR, minus the classifier's, newest first, each <= 4000, total <= REVIEW_CAP."""
    ok = [i for i in items if isinstance(i, dict) and i.get("author_association") in TRUSTED and isinstance(i.get("body"), str)
          and not i["body"].startswith(CLASSIFY)]
    ok.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
    out, n = [], 0
    for i in ok:
        i = {**i, "body": i["body"][:4000]}
        if n + len(i["body"]) > REVIEW_CAP:
            break
        out.append(i)
        n += len(i["body"])
    return out


def head_sha(root):
    """The 40-hex in PROJECT_ROOT/.git/HEAD (read without following a symlink), else None (detached HEAD only)."""
    try:
        fd = os.open(os.path.join(root, ".git", "HEAD"), os.O_RDONLY | os.O_NOFOLLOW)
        try:
            t = os.read(fd, 256).decode().strip()
        finally:
            os.close(fd)
    except (OSError, UnicodeDecodeError):
        return None
    return t if _SHA_RE.fullmatch(t) else None


def deploy_status(path=STATUS_PATH, owner=0) -> dict | None:
    """The validated `sha, outcome, reason, ts` of the deployer status file, else None.
    O_NOFOLLOW, regular file owned by `owner` (root) and not group/other writable, 4 KiB cap, exact field set, a regex per field."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != owner or st.st_mode & 0o022:
                return None
            raw = os.read(fd, STATUS_CAP + 1)
        finally:
            os.close(fd)
        d = json.loads(raw) if len(raw) <= STATUS_CAP else None
    except (OSError, ValueError):
        return None
    ok = isinstance(d, dict) and set(d) == set(STATUS_RE) and all(isinstance(d[k], str) and re.fullmatch(rx, d[k]) for k, rx in STATUS_RE.items())
    return d if ok else None


def deploy_reason(sha, path=STATUS_PATH, owner=0):
    """Fixed `reason` token of `deploy_status` when it is for `sha`, else 'unknown'. Never goes to a model."""
    d = deploy_status(path, owner)
    return d["reason"] if d and d["sha"] == sha else "unknown"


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


def pr_ci_verdict(body, sha, branch):
    """ok | pending | failed | unknown for the PR CI runs of `sha`; same shape as autodeploy.ci_verdict, `action_required` counts as pending."""
    runs = body.get("workflow_runs") if isinstance(body, dict) else None
    if not isinstance(runs, list):
        return "unknown"

    def full(r, k):
        v = r.get(k)
        return v.get("full_name") if isinstance(v, dict) else None
    mine = [r for r in runs if isinstance(r, dict) and r.get("head_sha") == sha and r.get("path") == ".github/workflows/ci.yml"
            and r.get("event") == "pull_request" and r.get("head_branch") == branch
            and full(r, "repository") == "%s/%s" % UPSTREAM and full(r, "head_repository") == "%s/%s" % (FORK_OWNER, UPSTREAM[1])]
    if any(r.get("status") == "completed" and r.get("conclusion") == "success" for r in mine):
        return "ok"
    if not mine or any(r.get("status") != "completed" or r.get("conclusion") == "action_required" for r in mine):
        return "pending"
    return "failed"


class SelfPR:
    """Token A (SELF_FORK_TOKEN) is used only for the fork branch delete; token C (SELF_PR_TOKEN) for everything else."""

    def __init__(self, fork_token, pr_token, *, opener=urllib_opener):
        self._tok = {"fork": fork_token, "pr": pr_token}
        self._open = opener
        self._exp = {}  # which -> days left, from the last response

    def expiring(self, now):
        return sorted(k for k, d in self._exp.items() if d is not None and d <= EXPIRY_DAYS)

    def days_left(self, which):
        return self._exp.get(which)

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
        """Review text: issue plus review comments through the TRUSTED filter and REVIEW_CAP."""
        n = _num(n)
        out = await self._list("comments", "/issues/%d/comments?per_page=100" % n)
        return trusted_comments(out + await self._list("review_comments", "/pulls/%d/comments?per_page=100" % n))

    async def issue_comments(self, n):
        """Raw issue comments (the classifier verdict lives here); the caller trusts by `verdict_of` only."""
        return await self._list("issue_comments", "/issues/%d/comments?per_page=100" % _num(n))

    async def reviews(self, n):
        return await self._list("reviews", "/pulls/%d/reviews?per_page=100" % _num(n))

    async def manifest_desc(self, name, sha):
        """Manifest `description` at `sha` as data (never run): size, TOML, name and length checked; raises SelfPrError otherwise."""
        if not (isinstance(name, str) and ZONE_RE.fullmatch("tools/self/%s/tool.py" % name) and isinstance(sha, str) and _SHA_RE.fullmatch(sha)):
            raise SelfPrError("self_pr_invalid")
        r = await self._call("manifest", "pr", "GET", "%s/contents/tools/self/%s/manifest.toml?ref=%s" % (_REPO, name, sha), (200,))
        try:
            if r["encoding"] != "base64" or type(r["size"]) is not int or r["size"] > MANIFEST_CAP:
                raise ValueError
            raw = base64.b64decode(r["content"])
            d = tomllib.loads(raw.decode()) if len(raw) <= MANIFEST_CAP else {}
            desc = d.get("description")
            if d.get("name") != name or not isinstance(desc, str) or not 1 <= len(desc) <= 300 or not clean(desc, 300):
                raise ValueError
        except (ValueError, KeyError, TypeError):  # binascii.Error and TOMLDecodeError are ValueErrors
            raise SelfPrError("self_pr_unavailable") from None
        return clean(desc, 300)

    async def files(self, n):
        return await self._list("files", "/pulls/%d/files?per_page=100" % _num(n))

    async def compare(self, base_sha, head_sha):
        if not (isinstance(base_sha, str) and isinstance(head_sha, str) and _SHA_RE.fullmatch(base_sha) and _SHA_RE.fullmatch(head_sha)):
            raise SelfPrError("self_pr_invalid")
        r = await self._call("compare", "pr", "GET", "%s/compare/%s...%s" % (_REPO, base_sha, head_sha), (200,))
        return r.get("status") if isinstance(r, dict) else None

    async def ci_runs(self, sha):
        """Raw workflow-runs body for the push CI of `sha` (same query as autodeploy); the caller filters it with autodeploy.ci_verdict."""
        if not (isinstance(sha, str) and _SHA_RE.fullmatch(sha)):
            raise SelfPrError("self_pr_invalid")
        return await self._call("ci_runs", "pr", "GET", "%s/actions/workflows/ci.yml/runs?head_sha=%s&event=push&branch=master&per_page=20" % (_REPO, sha), (200,))

    async def pr_ci_runs(self, sha):
        """Raw workflow-runs body for the pull_request CI of `sha` (token C); filter it with `pr_ci_verdict`."""
        if not (isinstance(sha, str) and _SHA_RE.fullmatch(sha)):
            raise SelfPrError("self_pr_invalid")
        return await self._call("pr_ci_runs", "pr", "GET", "%s/actions/workflows/ci.yml/runs?head_sha=%s&event=pull_request&per_page=20" % (_REPO, sha), (200,))

    async def merge_upstream(self):
        """Fork sync with token A (spec 3.2); anything but 200 raises."""
        await self._call("merge_upstream", "fork", "POST", _FORK + "/merge-upstream", (200,), {"branch": BASE})

    async def delete_branch(self, branch):
        """Token A against the fork (not upstream); REST because push_argv refuses delete refspecs."""
        b = self._branch(branch)
        await self._call("delete_branch", "fork", "DELETE", "%s/git/refs/heads/%s" % (_FORK, b), (204,))
