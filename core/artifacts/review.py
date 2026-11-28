"""Review file (spec 3.8) and the dependency list shown on the card (G050-05e). Pure: reads a candidate tree, returns text."""
import json
import os
import re
import stat

from core.artifacts.hashing import _file_sha, tree_sha256

_SKIP = {"vendor", "node_modules"}
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([A-Za-z0-9._+!-]+)")
LOCKS = ("requirements.lock", "package.json", "package-lock.json")


def deps_of(unit: str) -> list[tuple[str, str, str, bool]]:
    """(ecosystem, name, version, top_level) for the lock files directly in `unit`. Call only after C7 passed."""
    out = []
    p = os.path.join(unit, "requirements.lock")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            for line in re.sub(r"\\\r?\n", " ", f.read()).splitlines():
                if m := _PIN.match(line.strip()):
                    out.append(("PyPI", m.group(1).lower(), m.group(2), True))
    p = os.path.join(unit, "package-lock.json")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            lock = json.load(f)
        top = set()
        pj = os.path.join(unit, "package.json")
        if os.path.isfile(pj):
            with open(pj, encoding="utf-8") as f:
                j = json.load(f)
            top = {n for k in ("dependencies", "devDependencies", "optionalDependencies") for n in (j.get(k) or {})}
        for k, e in lock["packages"].items():
            if k:
                n = k.rsplit("node_modules/", 1)[-1]
                out.append(("npm", n, str(e.get("version", "")), n in top))
    return sorted(set(out), key=lambda d: (not d[3], d[0], d[1], d[2]))


def card_deps(deps, limit: int = 12) -> dict:
    """Names for the card: top-level first, the rest counted (the full list is in the review file)."""
    names = [f"{n}=={v}" for _, n, v, _ in deps]
    return {"python": sum(d[0] == "PyPI" for d in deps), "npm": sum(d[0] == "npm" for d in deps),
            "names": names[:limit], "more": max(0, len(names) - limit)}


def _fence(text: str) -> str:
    runs = re.findall(r"`+", text)
    return "`" * max(4, max(map(len, runs), default=0) + 1)


def _walk(root):
    for d, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(x for x in dirs if x not in _SKIP)
        for n in sorted(files) + [x for x in dirs]:
            p = os.path.join(d, n)
            yield os.path.relpath(p, root).replace(os.sep, "/"), p, os.lstat(p)


def render(*, code: str, type_: str, name: str, version: int | None, dept: str, purpose: str, sha: str, cand: str,
           manifests: dict, checks: list, deps: list, osv: str, parts: list | None = None, tool_desc: dict | None = None) -> str:
    L = [f"# Review {code}", "", f"- Type: {type_}  Name: {name}  Version: {version}  Dept: {dept}",
         f"- Content SHA-256: {sha}", f"- Purpose: {purpose[:1000]!r}", f"- Dependency scan: {osv}", "",
         "## Check report"] + [f"- {c['id']}: {'PASS' if c['ok'] else 'FAIL ' + str(c.get('token'))}" for c in checks]
    L += ["", "## Normalised manifests"]
    for k, m in manifests.items():
        L += [f"### {k}", "```json", json.dumps(m, indent=1, sort_keys=True, default=str), "```"]
    for k, d in (tool_desc or {}).items():  # G050-07 / G2-03: the live tools/list text, verbatim, one line each
        L += ["", f"## MCP tool descriptions ({k})"] + [f"- {t}: {json.dumps(x)}" for t, x in d.items()]
    if parts:
        L += ["", "## Part hashes"] + [f"- {p}: {tree_sha256(os.path.join(cand, 'parts', p))}" for p in parts]
    L += ["", f"## Dependencies ({len(deps)})"] + [f"- {e} {n}=={v}{' (top-level)' if t else ''}" for e, n, v, t in deps]
    L += ["", "## Tree (sha256, size)"]
    files = []
    for rel, p, st in _walk(cand):
        if stat.S_ISREG(st.st_mode):
            files.append((rel, p))
            L.append(f"- {rel}  {_file_sha(p)}  {st.st_size}")
        elif stat.S_ISLNK(st.st_mode):
            L.append(f"- {rel}  -> {os.readlink(p)}")
    for d, dirs, fs in os.walk(cand):
        for v in _SKIP & set(dirs):
            n = sum(len(f) for _, _, f in os.walk(os.path.join(d, v)))
            L.append(f"- {os.path.relpath(os.path.join(d, v), cand)}/  installed dependencies, {n} files (covered by the content hash)")
    L += ["", "## Source"]
    for rel, p in files:
        with open(p, "rb") as f:
            data = f.read()
        try:
            t = data.decode("utf-8")
        except UnicodeDecodeError:
            L += [f"### {rel}", "[binary file, not shown]"]
            continue
        fe = _fence(t)
        L += [f"### {rel}", fe, t.rstrip("\n"), fe]
    return "\n".join(L) + "\n"
