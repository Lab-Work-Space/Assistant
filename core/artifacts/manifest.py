"""Manifest parsing and schema (spec 5.2, C2/C4/C5/C6-names/C11/C15/C17). Pure: reads files, raises ManifestError(token)."""
import json
import os
import re
import tomllib
import unicodedata

import jsonschema
import yaml

NAME_RE = re.compile(r"^[a-z][a-z0-9]{1,15}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)(?!.*\.(local|localhost|internal)$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")
CLASSES = ("read", "write", "delete_recoverable", "irreversible")
TOOL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")  # same as core.mcp.host.TOOL_RE
ALLOW_RE = re.compile(r"^(praw|head:[A-Za-z0-9_-]{1,32})$")
MANIFEST_FILE = {"skill": "SKILL.md", "tool": "manifest.toml", "mcp": "server.toml", "plugin": "plugin.toml"}
MAX_MANIFEST = 16 * 1024
SCHEMA_STR_MAX = 200
DESC_MAX = 300  # G050-07 (overrides the 1024 of 5.2 for tool and server text)


class ManifestError(Exception):
    def __init__(self, token: str):
        super().__init__(token)
        self.token = token


def _bad(field):
    raise ManifestError(f"manifest_invalid:{field}")


def clean(s: str) -> None:
    """C15: no Cf/Cc characters except newline and tab."""
    if any(unicodedata.category(c) in ("Cf", "Cc") and c not in "\n\t" for c in s):
        raise ManifestError("skill_unreviewable")


def _str(d, k, lo, hi, required=True, default=None):
    if k not in d:
        if required:
            _bad(k)
        return default
    v = d[k]
    if not isinstance(v, str) or not lo <= len(v) <= hi:
        _bad(k)
    clean(v)
    return v


def _int(d, k, lo, hi, default):
    v = d.get(k, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        _bad(k)
    return v


def _allow(d):
    if "allow" not in d:
        return None  # server pre-fills the default (5.2)
    v = d["allow"]
    if not isinstance(v, list) or len(v) > 20 or not all(isinstance(x, str) and ALLOW_RE.fullmatch(x) for x in v):
        _bad("allow")
    return v


def _keys(d, allowed):
    for k in d:
        if k not in allowed:
            _bad(str(k)[:40])


def _hosts(d):
    v = d.get("hosts", [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        _bad("hosts")
    if len(v) > 10:
        raise ManifestError("too_many_hosts")
    if not all(HOST_RE.fullmatch(x) for x in v):
        raise ManifestError("host_invalid")
    return v


def _secrets(d, name):
    v = d.get("secrets", [])
    pat = re.compile(rf"^ART_{re.escape(name.upper())}_[A-Z0-9_]{{1,32}}$")
    if not isinstance(v, list) or len(v) > 5 or not all(isinstance(x, str) and pat.fullmatch(x) for x in v):
        raise ManifestError("secret_name_invalid")
    return v


def _class(v):
    if not isinstance(v, str) or v not in CLASSES:
        raise ManifestError("class_forbidden")
    return v


def _schema_strings(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from _schema_strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _schema_strings(v)
    elif isinstance(o, str):
        yield o


def check_schema(s) -> None:
    """C11 plus G050-07 string rules."""
    try:
        if (not isinstance(s, dict) or s.get("type") != "object" or s.get("additionalProperties") is not False
                or len(json.dumps(s, allow_nan=False)) > MAX_MANIFEST):  # N4: NaN/inf are invalid JSON for the model API
            raise ManifestError("schema_invalid")
        jsonschema.Draft202012Validator.check_schema(s)
        for x in _schema_strings(s):
            if len(x) > SCHEMA_STR_MAX:
                raise ManifestError("schema_invalid")
            clean(x)
    except (jsonschema.SchemaError, RecursionError, TypeError, ValueError):
        raise ManifestError("schema_invalid")


def _read(root, rel) -> str:
    p = os.path.join(root, rel)
    try:
        st = os.lstat(p)
        if not os.path.isfile(p) or os.path.islink(p) or st.st_size > MAX_MANIFEST:
            raise ManifestError(f"manifest_invalid:{rel}")
        with open(p, "rb") as f:
            return f.read().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise ManifestError(f"manifest_invalid:{rel}")


def _toml(root, rel) -> dict:
    try:
        return tomllib.loads(_read(root, rel))
    except (tomllib.TOMLDecodeError, RecursionError, MemoryError, ValueError):
        raise ManifestError(f"manifest_invalid:{rel}")


def parse_frontmatter(text: str):
    """YAML frontmatter without anchors or aliases (G050-11). Returns (dict, body)."""
    if not text.startswith("---\n"):
        _bad("frontmatter")
    end = text.find("\n---\n", 3)
    if end < 0:
        end = text.find("\n---", 3)
        if end < 0 or text[end + 4:].strip("\n"):
            _bad("frontmatter")
    fm, body = text[4:end], text[end + 5:]
    try:
        for ev in yaml.parse(fm, Loader=yaml.SafeLoader):
            if isinstance(ev, yaml.AliasEvent) or getattr(ev, "anchor", None):
                _bad("frontmatter")
        meta = yaml.safe_load(fm)
    except (yaml.YAMLError, RecursionError, MemoryError, ValueError):
        _bad("frontmatter")
    if not isinstance(meta, dict):
        _bad("frontmatter")
    return meta, body


def load(root, type_: str) -> dict:
    """Parse and validate the type's manifest under root. Returns a normalised dict; raises ManifestError(token)."""
    if type_ == "skill":
        clean(_read(root, "SKILL.md"))
        meta, body = parse_frontmatter(_read(root, "SKILL.md"))
        _keys(meta, {"name", "description", "allow", "triggers"})
        tr = meta.get("triggers", [])
        if (not isinstance(tr, list) or len(tr) > 10
                or not all(isinstance(x, str) and 1 <= len(x) <= 40 for x in tr)):
            _bad("triggers")
        if not body.strip():
            _bad("body")
        return {"name": _str(meta, "name", 1, 64), "description": _str(meta, "description", 1, 300),
                "allow": _allow(meta), "triggers": tr}
    m = _toml(root, MANIFEST_FILE[type_])
    if type_ == "plugin":
        _keys(m, {"name", "description", "allow", "parts"})
        parts = m.get("parts")
        if not isinstance(parts, list) or not parts:
            _bad("parts")
        if len(parts) > 10:
            raise ManifestError("too_large:parts")
        seen = set()
        for p in parts:
            if not isinstance(p, dict):
                _bad("parts")
            _keys(p, {"type", "name", "path"})
            if p.get("type") not in ("skill", "tool", "mcp") or not isinstance(p.get("name"), str) \
                    or p.get("path") != f"parts/{p['name']}" or p["name"] in seen:
                _bad("parts")
            seen.add(p["name"])
        return {"name": _str(m, "name", 1, 64), "description": _str(m, "description", 1, 1024),
                "allow": _allow(m), "parts": parts}
    name = _str(m, "name", 1, 64)
    out = {"name": name, "description": _str(m, "description", 1, DESC_MAX), "allow": _allow(m)}
    lang = m.get("language")
    if type_ == "tool":
        _keys(m, {"name", "description", "language", "class", "timeout_s", "hosts", "secrets", "allow", "input_schema"})
        if "language" not in m:
            _bad("language")
        if lang != "python":
            raise ManifestError("language_invalid")
        if "class" not in m:
            _bad("class")
        out.update(language=lang, **{"class": _class(m["class"])}, timeout_s=_int(m, "timeout_s", 1, 120, 30),
                   hosts=_hosts(m), secrets=_secrets(m, name))
        if "input_schema" not in m:
            _bad("input_schema")
        check_schema(m["input_schema"])
        out["input_schema"] = m["input_schema"]
        return out
    _keys(m, {"name", "description", "language", "entry", "call_timeout_s", "hosts", "secrets", "allow"})
    if "language" not in m:
        _bad("language")
    if lang not in ("python", "node"):
        raise ManifestError("language_invalid")
    entry = _str(m, "entry", 1, 200)
    if os.path.isabs(entry) or ".." in entry.split("/") or "\\" in entry or not os.path.isfile(os.path.join(root, entry)) \
            or os.path.islink(os.path.join(root, entry)):
        _bad("entry")
    out.update(language=lang, entry=entry, call_timeout_s=_int(m, "call_timeout_s", 5, 120, 60),
               hosts=_hosts(m), secrets=_secrets(m, name))
    pol = _toml(root, "policy.toml")
    _keys(pol, {"tools"})
    tools = pol.get("tools")
    if not isinstance(tools, dict) or not 1 <= len(tools) <= 50:
        _bad("policy.tools")
    for t, v in tools.items():
        if not TOOL_RE.fullmatch(t) or not isinstance(v, dict) or set(v) != {"class"}:
            _bad("policy.tools")
        _class(v["class"])
    out["policy"] = {t: v["class"] for t, v in tools.items()}
    return out
