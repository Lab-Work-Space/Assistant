"""Self-change tier classifier (TASK-088, spec 5.6/5.7). stdlib only.

decide() is pure: it takes data already fetched through the API and never
checks out, imports or runs PR code. It never raises and prints nothing.
"""
import json
import re
import sys

if sys.version_info < (3, 11):
    sys.exit(1)
import tomllib

# No re.IGNORECASE anywhere (G1T088-17c).
ZONE_RE = re.compile(r"tools/self/([a-z][a-z0-9]{1,15})/(manifest\.toml|tool\.py|cases\.json)")
NAME_RE = re.compile(r"[a-z][a-z0-9]{1,15}")
MARKER_RE = re.compile(
    r"<!-- employee-self v1 code=(CT-[A-Z]{2,4}-[0-9]{4,}) run=([1-9][0-9]{0,5}) "
    r"taint=(clean|tainted) head=([0-9a-f]{40}) -->")
VERDICT_RE = re.compile(r"(auto|founder|pending)")
HEAD_RE = re.compile(r"[0-9a-f]{40}")
REASONS_RE = re.compile(r"[a-z_]+(,[a-z_]+)*|none")
FILES = ("manifest.toml", "tool.py", "cases.json")
KEYS = {"name", "description", "language", "class", "timeout_s", "hosts", "secrets", "allow", "input_schema"}
PENDING_ONLY = {"marker_stale", "auto_merge_off"}
BOT, FORK = "Labworkspace309", "Labworkspace309/Assistant"


def _get(d, *path):
    for k in path:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def _marker(pr, add):
    body = pr.get("body")
    body = body if isinstance(body, str) else ""
    n = body.count("employee-self")
    if n == 0:
        return add("marker_missing")
    if n > 1:
        return add("marker_dup")
    mk = MARKER_RE.fullmatch(body.rstrip().rsplit("\n", 1)[-1])
    if not mk:
        return add("marker_invalid")
    code, _, taint, head = mk.groups()
    if not str(_get(pr, "head", "ref")).startswith("ai/" + code.lower() + "-"):
        add("marker_branch")
    if taint == "tainted":
        add("tainted")
    if head != _get(pr, "head", "sha"):
        add("marker_stale")


def _manifest(text, name, add):
    try:
        mf = tomllib.loads(text)
    except Exception:  # TOMLDecodeError, RecursionError, TypeError on None
        return add("manifest_parse")
    if not set(mf) <= KEYS:
        add("manifest_keys")
    n = mf.get("name")
    if not (isinstance(n, str) and NAME_RE.fullmatch(n) and n == name):
        add("manifest_name")
    d = mf.get("description")
    if not (isinstance(d, str) and 1 <= len(d) <= 300):
        add("manifest_desc")
    if mf.get("language") != "python":
        add("manifest_language")
    if mf.get("class") != "read":
        add("manifest_class")
    t = mf.get("timeout_s", 1)
    if not (isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= 30):
        add("manifest_timeout")
    if any(k in mf and mf[k] != [] for k in ("hosts", "secrets", "allow")):
        add("manifest_grants")
    s = mf.get("input_schema")
    if not (isinstance(s, dict) and s.get("type") == "object" and s.get("additionalProperties") is False):
        add("manifest_schema")
    if isinstance(s, dict):
        # shortcut: compact UTF-8 JSON is the size rule; T88-21 discovery must use the same encoding.
        if len(json.dumps(s, separators=(",", ":"), ensure_ascii=False, default=str).encode()) > 2048:
            add("manifest_schema_size")


def _cases(text, add):
    try:
        c = json.loads(text).get("cases")
    except Exception:  # bad JSON, RecursionError, None, top level not an object
        return add("cases_invalid")
    if not (isinstance(c, list) and 1 <= len(c) <= 20 and all(isinstance(x, dict) for x in c)):
        add("cases_invalid")


def _decide(pr, files, zone_tree, manifest_text, cases_text, auto_merge_allowed):
    reasons = []

    def add(r):
        if r not in reasons:
            reasons.append(r)

    if pr["user"]["login"] != BOT or _get(pr, "head", "repo", "full_name") != FORK:
        add("not_bot_fork")
    if pr.get("draft") is not False:
        add("draft")
    if _get(pr, "base", "ref") != "master":
        add("base_not_master")
    _marker(pr, add)
    cf = pr.get("changed_files")
    if not isinstance(cf, int) or isinstance(cf, bool):
        add("files_mismatch")
    elif cf > 20:
        add("too_many_files")
    elif len(files) != cf:
        add("files_mismatch")
    if auto_merge_allowed is not True:
        add("auto_merge_off")
    if "too_many_files" in reasons or "files_mismatch" in reasons:
        return reasons  # file list is not the PR's file list; nothing below can be trusted

    names, status, bad = set(), {}, False
    for f in files:
        paths = [f["filename"]] + ([f["previous_filename"]] if f.get("previous_filename") is not None else [])
        ms = [ZONE_RE.fullmatch(p) if isinstance(p, str) else None for p in paths]
        if not all(ms):
            bad = True
            continue
        names.update(m.group(1) for m in ms)
        status[f["filename"]] = f.get("status")
    if bad:
        add("outside_zone")
    if len(names) > 1:
        add("multi_tool")
    if any(s in ("renamed", "copied") for s in status.values()):
        add("rename")
    if bad or len(names) != 1:
        if not files:
            add("missing_file")
        return reasons  # nothing to inspect for a single tool

    (name,) = names
    removed = [s == "removed" for s in status.values()]
    tool = zone_tree.get("tool")
    if any(removed):
        if not all(removed):
            add("mixed_delete")
        if tool is not None or len(removed) != 3:
            add("partial_delete")
        if tool is None and all(removed) and len(removed) == 3:
            return reasons  # whole-tool deletion: manifest rules skipped (reverse op 3.8)
    # tools/self trees must be plain trees; they are only absent in a whole-tool delete
    for k in ("tools", "self"):
        e = zone_tree.get(k)
        if not (isinstance(e, dict) and e.get("mode") == "040000" and e.get("type") == "tree"):
            add("tree_mode")
    ents = tool["entries"] if isinstance(tool, dict) and tool.get("name") == name else []
    have = [e["name"] for e in ents]
    if any(n not in have for n in FILES):
        add("missing_file")
    if any(n not in FILES for n in have) or len(set(have)) != len(have):
        add("extra_file")
    if any(e.get("mode") != "100644" or e.get("type") != "blob" for e in ents):
        add("mode")
    if any(not (isinstance(e.get("size"), int) and e["size"] <= 65536) for e in ents):
        add("too_large")
    _manifest(manifest_text, name, add)
    _cases(cases_text, add)
    return reasons


def decide(pr, files, zone_tree, manifest_text, cases_text, auto_merge_allowed):
    """Return (verdict, reasons). verdict in auto|founder|pending; reasons is a list of [a-z_]+ tokens.

    pr: GET /pulls/{n} dict. files: GET /pulls/{n}/files list (empty when changed_files > 20).
    zone_tree: {"tools": {mode,type}|None, "self": {mode,type}|None,
                "tool": {"name": str, "entries": [{name,mode,type,size}]}|None} read at H.
    auto_merge_allowed: raw `allow_auto_merge` from GET /repos (None when missing).
    Fail-closed: any unexpected input gives ("founder", ["decide_error"]).
    """
    try:
        reasons = _decide(pr, files, zone_tree, manifest_text, cases_text, auto_merge_allowed)
    except Exception:
        return "founder", ["decide_error"]
    if any(r not in PENDING_ONLY for r in reasons):
        return "founder", reasons
    return ("pending" if reasons else "auto"), reasons


def emit(pr, verdict, reasons):
    """GITHUB_OUTPUT text for job decide: only regex-validated tokens, never PR-derived strings."""
    head = _get(pr, "head", "sha")
    r = ",".join(reasons) or "none"
    if not (VERDICT_RE.fullmatch(str(verdict)) and HEAD_RE.fullmatch(str(head)) and REASONS_RE.fullmatch(r)):
        raise ValueError("invalid output")
    return f"verdict={verdict}\nhead={head}\nreasons={r}\n"


# ---- T88-31: API modes. Tests inject `api(method, path, body=None) -> (status, data)`. ----
# Pinned in one place; P-SC10 recorded the real text: "Pull request Pull request is in clean status" and, while a
# non-required check such as this `act` job is still running, "... is in unstable status". Anything else fails closed.
CLEAN_STATUS = "Pull request is in clean status"
UNSTABLE_STATUS = "Pull request is in unstable status"
MARK = "<!-- self-classify v1 -->"
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
NUM_RE = re.compile(r"[1-9][0-9]{0,8}")
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
GQL_ENABLE = ("mutation($id:ID!,$oid:GitObjectID!){enablePullRequestAutoMerge(input:{pullRequestId:$id,"
              "mergeMethod:SQUASH,expectedHeadOid:$oid}){clientMutationId}}")
GQL_DISABLE = ("mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id})"
               "{clientMutationId}}")


def _http(token):
    import urllib.error
    import urllib.request

    def api(method, path, body=None):
        url = "https://api.github.com/" + path
        req = urllib.request.Request(
            url, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw, st = r.read(), r.status
        except urllib.error.HTTPError as e:
            raw, st = e.read(), e.code
        try:
            return st, json.loads(raw) if raw else None
        except ValueError:
            return st, None
    return api


def _ok(res, *codes):
    if res[0] not in (codes or (200, 201)):
        raise RuntimeError("api_status")
    return res[1]


def _pages(api, path):
    out = []
    for page in range(1, 101):
        d = _ok(api("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}"))
        if not isinstance(d, list):
            raise RuntimeError("api_shape")
        out += d
        if not d:
            return out
    raise RuntimeError("api_pages")


def _tree(api, repo, sha):
    st, d = api("GET", f"repos/{repo}/git/trees/{sha}")
    if st == 404:
        return None
    return {e["path"]: e for e in _ok((st, d))["tree"]}


def _blob(api, repo, ent):
    if not (ent.get("type") == "blob" and isinstance(ent.get("size"), int) and ent["size"] <= 65536):
        return None  # decide() flags mode or too_large; nothing to parse
    import base64
    d = _ok(api("GET", f"repos/{repo}/git/blobs/{ent['sha']}"))
    return base64.b64decode(d["content"]).decode("utf-8", "replace")


def _fetch_decide(api, repo, n):
    pr = _ok(api("GET", f"repos/{repo}/pulls/{n}"))
    cf = pr.get("changed_files")
    files = _pages(api, f"repos/{repo}/pulls/{n}/files") if isinstance(cf, int) and 0 < cf <= 20 else []
    head = _get(pr, "head", "sha")
    zt, mf, cs = {"tools": None, "self": None, "tool": None}, None, None
    ms = [ZONE_RE.fullmatch(f.get("filename")) for f in files if isinstance(f.get("filename"), str)]
    name = next((m.group(1) for m in ms if m), None)
    if name and isinstance(head, str) and HEAD_RE.fullmatch(head):
        ent, level = _tree(api, repo, head), None
        for key in ("tools", "self", name):
            e = ent.get(key) if ent else None
            if e is None:
                break
            if key != name:
                zt[key] = {"mode": e.get("mode"), "type": e.get("type")}
            if e.get("type") != "tree" or not HEAD_RE.fullmatch(str(e.get("sha"))):
                break
            ent = _tree(api, repo, e["sha"])
            if key == name and ent is not None:
                zt["tool"] = {"name": name, "entries": [
                    {"name": k, "mode": v.get("mode"), "type": v.get("type"), "size": v.get("size")}
                    for k, v in ent.items()]}
                if "manifest.toml" in ent:
                    mf = _blob(api, repo, ent["manifest.toml"])
                if "cases.json" in ent:
                    cs = _blob(api, repo, ent["cases.json"])
    return pr, files, zt, mf, cs


def _undo(api, repo, n, slug):
    """Disable auto-merge and dismiss every App approval. Never approves, labels or comments."""
    pr = _ok(api("GET", f"repos/{repo}/pulls/{n}"))
    if pr.get("auto_merge") is not None:
        _ok(api("POST", "graphql", {"query": GQL_DISABLE, "variables": {"id": pr["node_id"]}}))
    for r in _pages(api, f"repos/{repo}/pulls/{n}/reviews"):
        if r.get("state") == "APPROVED" and _get(r, "user", "login") == slug + "[bot]":
            _ok(api("PUT", f"repos/{repo}/pulls/{n}/reviews/{int(r['id'])}/dismissals",
                    {"message": "self-classify: not auto", "event": "DISMISS"}))


def _label(api, repo, n, add, remove):
    if add:
        _ok(api("POST", f"repos/{repo}/issues/{n}/labels", {"labels": [add]}))
    _ok(api("DELETE", f"repos/{repo}/issues/{n}/labels/{remove.replace(':', '%3A')}"), 200, 204, 404)


def _comment(api, repo, n, slug, verdict, head, reasons):
    body = f"{MARK}\nverdict={verdict} head={head} reasons={reasons}"
    old = [c for c in _pages(api, f"repos/{repo}/issues/{n}/comments")
           if _get(c, "user", "login") == slug + "[bot]" and str(c.get("body", "")).split("\n", 1)[0] == MARK]
    if old:
        _ok(api("PATCH", f"repos/{repo}/issues/comments/{int(old[0]['id'])}", {"body": body}))
    else:
        _ok(api("POST", f"repos/{repo}/issues/{n}/comments", {"body": body}))


def _auto(api, repo, n, slug, head):
    """Spec 5.6 auto steps. Returns the verdict actually applied (auto, or pending on a stale head or off switch)."""
    pr = _ok(api("GET", f"repos/{repo}/pulls/{n}"))
    if _get(pr, "head", "sha") != head:
        return "pending", "marker_stale"
    if _ok(api("GET", f"repos/{repo}")).get("allow_auto_merge") is not True:
        return "pending", "auto_merge_off"
    _label(api, repo, n, "self:auto", "self:founder")
    revs = _pages(api, f"repos/{repo}/pulls/{n}/reviews")
    if not any(r.get("state") == "APPROVED" and _get(r, "user", "login") == slug + "[bot]"
               and r.get("commit_id") == head for r in revs):
        _ok(api("POST", f"repos/{repo}/pulls/{n}/reviews",
                {"commit_id": head, "event": "APPROVE", "body": "self-classify: auto tier"}))
    st, d = api("POST", "graphql", {"query": GQL_ENABLE, "variables": {"id": pr["node_id"], "oid": head}})
    errs = d.get("errors") if st == 200 and isinstance(d, dict) else None
    if st != 200 or not isinstance(d, dict) or (errs is None and d.get("data") is None):
        raise RuntimeError("gql")
    if errs:
        if not all(isinstance(e, dict) and any(t in str(e.get("message")) for t in (CLEAN_STATUS, UNSTABLE_STATUS))
                   for e in errs):
            raise RuntimeError("gql")
        _ok(api("PUT", f"repos/{repo}/pulls/{n}/merge", {"sha": head, "merge_method": "squash"}))
    return "auto", None


def _act(env, api):
    repo, n, slug = env.get("REPO", ""), env.get("PR_NUMBER", ""), env.get("APP_SLUG", "")
    if not (REPO_RE.fullmatch(repo) and NUM_RE.fullmatch(n) and SLUG_RE.fullmatch(slug)):
        return 1
    verdict, head, reasons = env.get("VERDICT", ""), env.get("HEAD", ""), env.get("REASONS", "")
    valid = (env.get("DECIDE_RESULT") == "success" and env.get("GITHUB_RUN_ATTEMPT") == "1"
             and VERDICT_RE.fullmatch(verdict) and HEAD_RE.fullmatch(head) and REASONS_RE.fullmatch(reasons))
    if not valid:
        _undo(api, repo, n, slug)  # G1R2-01, G1R2-02
        return 1
    if verdict == "auto":
        verdict, extra = _auto(api, repo, n, slug, head)
        if extra:
            reasons = extra if reasons == "none" else f"{reasons},{extra}"
    if verdict != "auto":
        _undo(api, repo, n, slug)
        _label(api, repo, n, "self:founder" if verdict == "founder" else None, "self:auto")
    _comment(api, repo, n, slug, verdict, head, reasons)
    return 0


def run_mode(mode, env, api):
    """Returns the exit code. Prints only fixed tokens, never API data or a traceback (G1R2-05)."""
    try:
        if mode == "decide":
            repo, n = env.get("REPO", ""), env.get("PR_NUMBER", "")
            if not (REPO_RE.fullmatch(repo) and NUM_RE.fullmatch(n)):
                return 1
            pr, files, zt, mf, cs = _fetch_decide(api, repo, n)
            # act is the only reader of allow_auto_merge (G1R2-03): True here.
            out = emit(pr, *decide(pr, files, zt, mf, cs, True))
            with open(env["GITHUB_OUTPUT"], "a") as f:
                f.write(out)
            return 0
        if mode == "act":
            return _act(env, api)
        return 1
    except BaseException as e:
        if mode == "act":
            try:
                _undo(api, env["REPO"], env["PR_NUMBER"], env["APP_SLUG"])
            except BaseException:
                pass
        print(f"self-classify {mode} failed: {type(e).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    import os
    m = sys.argv[1] if len(sys.argv) == 2 else ""
    tok = os.environ.get("APP_TOKEN" if m == "act" else "GH_TOKEN", "")
    sys.exit(run_mode(m, dict(os.environ), _http(tok)) if tok else 1)
