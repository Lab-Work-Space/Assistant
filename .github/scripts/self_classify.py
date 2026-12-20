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


if __name__ == "__main__":
    sys.exit(1)  # shortcut: decide/act modes (API fetch, labels, approve) land in T88-31 follow-up; fail closed
