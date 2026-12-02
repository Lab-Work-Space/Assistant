"""Parser for tools/access.toml (spec 5.2). Any error invalidates the whole file (fail closed)."""
import re
import tomllib

_DEPT = re.compile(r"^[A-Z]{2,4}$")


class AccessError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def parse(path, names) -> tuple[dict[str, tuple[str, ...]], frozenset[str]]:
    """One parse -> ({tool name: depts}, names with `catalog = true`). `names` = the tool names known to the loader. Raises AccessError."""
    try:
        with open(path, "rb") as f:
            d = tomllib.load(f)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise AccessError("access_unreadable") from None
    if set(d) != {"tools"} or not isinstance(d["tools"], dict):
        raise AccessError("access_unknown_key")
    out, cat = {}, set()
    for n, t in d["tools"].items():
        if n not in names:
            raise AccessError("access_unknown_tool")
        if not isinstance(t, dict) or "depts" not in t or set(t) - {"depts", "catalog"}:
            raise AccessError("access_unknown_key")
        if "catalog" in t:
            if not isinstance(t["catalog"], bool):  # G1T078-04: a real bool, not 1 or "true"
                raise AccessError("access_bad_catalog")
            if t["catalog"]:
                cat.add(n)
        dp = t["depts"]
        if not isinstance(dp, list) or not dp or not all(isinstance(x, str) and (x == "*" or _DEPT.fullmatch(x)) for x in dp):
            raise AccessError("access_bad_dept")
        out[n] = tuple(dp)
    return out, frozenset(cat)


def load(path, names) -> dict[str, tuple[str, ...]]:
    return parse(path, names)[0]


def catalog(path, names) -> frozenset[str]:
    return parse(path, names)[1]
