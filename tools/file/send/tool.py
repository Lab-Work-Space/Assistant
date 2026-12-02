"""file_send (TASK-080): post model-written text as one file. Never logs the stem or the content."""
import re
import time
from xml.parsers import expat

from core.interfaces import ToolResult
from core.tools_builtin.service import ToolErr, clean_text

EXTS = ("svg", "html", "css", "js", "ts", "py", "json", "csv", "md", "txt", "xml", "yaml")
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}")
RESERVED = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])", re.I)
MAX_CHARS = 100_000

SPEC = {
    "name": "file_send",
    "description": ("Post text as one downloadable file: SVG, HTML, CSS, JS, TS, Python, JSON, CSV, Markdown, TXT, XML or YAML. "
                    "Use it for any complete file or code over about 15 lines instead of pasting it into chat; then say in "
                    "at most three lines what the file is. SVG: no scripts, event handlers or external links."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["ext", "content"], "properties": {
        "filename": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$", "default": "file"},
        "ext": {"type": "string", "enum": list(EXTS)},
        "content": {"type": "string", "minLength": 1, "maxLength": MAX_CHARS}}},
    "class": "read",
    "timeout_s": 30,
    "setting": "tools.file.enabled",
    "sandbox": False,
}

# ---- SVG active-content check (G1T080-01): the XML parser is the primary control, with an element allowlist
SVG_NS, XLINK_NS, XML_NS = "http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink", "http://www.w3.org/XML/1998/namespace"
SVG_EL = frozenset(
    "svg g defs symbol use title desc metadata path rect circle ellipse line polyline polygon text tspan textPath "
    "linearGradient radialGradient stop pattern clipPath mask marker image style switch filter feGaussianBlur feOffset "
    "feBlend feColorMatrix feComposite feFlood feMerge feMergeNode feDropShadow feTurbulence feDisplacementMap "
    "feMorphology feTile feComponentTransfer feFuncR feFuncG feFuncB feFuncA".split())
_WS = re.compile(r"[\x00-\x20\x7f]+")
_REF_OK = re.compile(r"#|data:image/(?:png|jpeg|webp|gif);base64,", re.I)
_URL = re.compile(r"url\(['\"]?([^'\")]*)")


class _Bad(Exception):
    pass


def _css_bad(t: str) -> bool:
    t = _WS.sub("", t).lower()
    return "\\" in t or "@import" in t or "image-set(" in t or "image(" in t or "cross-fade(" in t or any(not _REF_OK.match(m) for m in _URL.findall(t))


def _no(*_a):
    raise _Bad


def svg_check(s: str) -> None:
    if "<svg" not in s.lower():
        raise ToolErr("file_content_mismatch")
    p, stack, css = expat.ParserCreate(namespace_separator=" "), [], []

    def start(name, attrs):
        if stack and stack[-1] == "style":  # G2T080-02: no markup inside <style>
            raise _Bad
        ns, _, local = name.rpartition(" ")
        if ns != SVG_NS or local not in SVG_EL:
            raise _Bad
        for k, v in attrs.items():
            kns, _, kl = k.rpartition(" ")
            if kl.lower().startswith("on") or kns not in ("", XLINK_NS) and not (kns == XML_NS and kl in ("space", "lang")):
                raise _Bad
            flat = _WS.sub("", v)
            if kl == "href" and not _REF_OK.match(flat) or "javascript:" in flat.lower() \
                    or (kl == "style" and not kns or "url(" in v.lower() or "\\" in v) and _css_bad(v):  # G2T080-01
                raise _Bad
        stack.append(local)
        css.append("")

    def end(_name):
        text, el = css.pop(), stack.pop()
        if el == "style" and _css_bad(text):
            raise _Bad

    def chars(d):
        if stack and stack[-1] == "style":
            css[-1] += d

    def decl(_version, encoding, _standalone):
        if encoding and encoding.lower().replace("_", "-") not in ("utf-8", "utf8"):  # G2T080-03: content is sent as UTF-8
            raise _Bad

    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.ProcessingInstructionHandler = p.ExternalEntityRefHandler = _no
    p.XmlDeclHandler = decl
    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, chars
    try:
        p.Parse(s, True)
    except (_Bad, expat.ExpatError):
        raise ToolErr("file_active_content") from None


async def run(args: dict, env) -> ToolResult:
    t0, ext, stem, n = time.monotonic(), args.get("ext"), args.get("filename", "file"), 0
    try:
        if ext not in EXTS:
            raise ToolErr("file_bad_ext")
        if not isinstance(stem, str) or not FILENAME.fullmatch(stem) or RESERVED.fullmatch(stem):
            raise ToolErr("file_bad_name")
        c = args.get("content")
        if not isinstance(c, str) or len(c) > MAX_CHARS:  # size before cleaning or parsing (G1T080-08)
            raise ToolErr("file_too_large")
        text = clean_text(c)
        if not text.strip():
            raise ToolErr("file_empty")
        if ext == "svg":
            svg_check(text)
        data = text.encode("utf-8")
        n = len(data)
        mid = await env.tctx.sink.send_file(f"{stem}.{ext}", data)
    except ToolErr as e:
        _log(env, ext=ext if ext in EXTS else "invalid", bytes=0, ms=int((time.monotonic() - t0) * 1000), error=e.token)
        raise
    _log(env, ext=ext, bytes=n, ms=int((time.monotonic() - t0) * 1000), error=None)
    return ToolResult(ok=True, content=f"posted {stem}.{ext}, {n} bytes", data={"file": f"{stem}.{ext}", "size": n, "message_id": mid})


def _log(env, **f):
    try:
        env.app.log.write_log("tools", "tools.file", "ERROR" if f.get("error") else "INFO", **f)
    except Exception:  # logging never breaks a call
        pass
