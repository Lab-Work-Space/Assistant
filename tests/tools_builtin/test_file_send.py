"""TASK-080: file_send (spec 7 T-14..T-21; Gate 1 G1T080-01, -04, -05, -07, -08) and the adapter reference input (T-11)."""
import importlib.util
import re
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from google.genai import types

from core.agents.engine import untainted
from core.functions.logs.masking import mask_secrets
from core.interfaces import ToolResult
from core.provider.google import adapter as A
from core.tools_builtin.service import ToolErr, clean_text
from tests.test_agent_engine import Log

ROOT = Path(__file__).resolve().parents[2]
_s = importlib.util.spec_from_file_location("t_file_send", ROOT / "tools/file/send/tool.py")
tool = importlib.util.module_from_spec(_s)
_s.loader.exec_module(tool)

SVGNS = 'xmlns="http://www.w3.org/2000/svg"'
H = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/2000/svg" xmlns:h="http://www.w3.org/1999/xhtml" '
     'xmlns:xlink="http://www.w3.org/1999/xlink">')
OK_SVG = f'<svg {SVGNS} viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
SECRET = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"

BYPASS = {  # the 13 Gate 1 probes (docs/security/2026-12-03-gate1-image-edit-and-code-files.md G1T080-01)
    "prefixed script": H + '<x:script>alert(1)</x:script></svg>',
    "xhtml script": H + '<h:script>alert(1)</h:script></svg>',
    "xhtml img src": H + '<h:img src="https://evil/p.png"/></svg>',
    "xhtml meta refresh": H + '<h:meta http-equiv="refresh" content="0;url=https://evil"/></svg>',
    "animate href entity js": H + '<a><set attributeName="href" to="&#106;avascript:alert(1)"/><rect width="9" height="9"/></a></svg>',
    "animate href tab js": H + '<a><animate attributeName="href" values="java\tscript:alert(1)"/><rect/></a></svg>',
    "fill url entity": H + '<rect fill="url&#40;https://evil/x#g)"/></svg>',
    "style cdata split": H + '<style><![CDATA[rect{fill:ur]]><![CDATA[l(https://evil/x#g)}]]></style></svg>',
    "style comment split": H + '<style>rect{fill:ur<!---->l(https://evil/x)}</style></svg>',
    "css escape url": H + '<style>rect{fill:u\\72l(https://evil/x)}</style></svg>',
    "css escape import": H + '<style>@\\69mport "https://evil/a.css";</style></svg>',
    "entity import": H + '<style>&#64;import "https://evil/a.css";</style></svg>',
    "image-set": H + '<style>svg{background-image:image-set("https://evil/x" 1x)}</style></svg>',
    # Gate 2 (docs/security/2026-12-03-gate2-image-edit-and-code-files.md)
    "G2-01 fill css escape": H + '<rect fill="u\\72l(https://evil/x#g)"/></svg>',
    "G2-01 filter css escape": H + '<rect filter="\\75rl(https://evil/f)"/></svg>',
    "G2-01 mask css escape": H + '<rect mask="U\\52L(https://evil/m)"/></svg>',
    "G2-02 element in style": H + '<style><g>@import "https://evil/a.css";</g></style></svg>',
    "G2-03 css image()": H + '<style>rect{fill:image("https://evil/x")}</style></svg>',
    "G2-03 css cross-fade()": H + '<style>rect{fill:cross-fade("https://evil/x", "#a")}</style></svg>',
    "G2-03 non-utf8 decl": '<?xml version="1.0" encoding="UTF-16"?>' + H + '</svg>',
}
SPEC_CASES = {  # T-17 originals
    "script": f'<svg {SVGNS}><script>1</script></svg>', "onload": f'<svg {SVGNS}><rect onload="1"/></svg>',
    "foreignObject": f'<svg {SVGNS}><foreignObject/></svg>', "href https": f'<svg {SVGNS}><image href="https://x"/></svg>',
    "url http": f'<svg {SVGNS}><rect fill="url(http://x)"/></svg>', "entity": f'<!DOCTYPE svg [<!ENTITY a "b">]><svg {SVGNS}/>',
    "xlink ext": f'<svg {SVGNS} xmlns:xlink="http://www.w3.org/1999/xlink"><image xlink:href="https://evil/x"/></svg>',
    "href entity js": f'<svg {SVGNS}><use href="&#106;avascript:1"/></svg>',
    "data svg": f'<svg {SVGNS}><image href="data:image/svg+xml;base64,AAAA"/></svg>',
    "pi": f'<?xml-stylesheet href="x"?><svg {SVGNS}/>', "no namespace": "<svg><rect/></svg>", "a element": f'<svg {SVGNS}><a href="#x"/></svg>',
    "on attr case": f'<svg {SVGNS}><rect OnClick="1"/></svg>', "style attr import": f'<svg {SVGNS}><rect style="@import x"/></svg>',
    "broken": f"<svg {SVGNS}><rect>",
}
GOOD = {
    "gradient": f'<svg {SVGNS}><defs><linearGradient id="g"><stop offset="0" stop-color="#f00"/></linearGradient></defs>'
                f'<style>.a{{fill:url(#g)}}</style><rect class="a" fill="url(#g)"/><use href="#a"/></svg>',
    "raster": f'<svg {SVGNS}><image href="data:image/png;base64,iVBORw0KGgo="/></svg>',
    "thai onion": f'<svg {SVGNS}><text>โลโก้ a onion = 1 url(x)</text></svg>',
    "xml decl": f'<?xml version="1.0" encoding="UTF-8"?><svg {SVGNS}/>',
    "xml space": f'<svg {SVGNS}><text xml:space="preserve">a</text></svg>',
    "DEF-02 noise filter": f'<svg {SVGNS}><filter id="n"><feTurbulence baseFrequency="0.8"/><feDisplacementMap scale="4"/>'
                           f'<feComponentTransfer><feFuncA type="linear" slope="0.5"/></feComponentTransfer></filter>'
                           f'<rect filter="url(#n)" width="9" height="9"/></svg>',
}


def chk(s):
    try:
        tool.svg_check(s)
        return "ok"
    except ToolErr as e:
        return e.token


@pytest.mark.parametrize("k", BYPASS)
def test_t17_gate1_bypass_refused(k):
    assert chk(BYPASS[k]) == "file_active_content"


@pytest.mark.parametrize("k", SPEC_CASES)
def test_t17_spec_refusals(k):
    assert chk(SPEC_CASES[k]) == ("file_active_content")


@pytest.mark.parametrize("k", GOOD)
def test_t17_normal_logos_pass(k):
    assert chk(GOOD[k]) == "ok"


def test_t17_no_svg_mismatch():
    assert chk("<html/>") == "file_content_mismatch"


def test_big_svg_fast():
    s = f"<svg {SVGNS}>" + '<rect width="1" height="1"/>' * 3500 + "</svg>"
    assert len(s) <= tool.MAX_CHARS
    t = time.monotonic()
    tool.svg_check(s)
    assert time.monotonic() - t < 1


class Sink:
    def __init__(self): self.files = []

    async def send_file(self, name, data, content=""):
        self.files.append((name, data))
        return 77


def env():
    log = Log()
    return NS(tctx=NS(sink=Sink()), app=NS(log=log)), log


async def call(args, e=None):
    e = e or env()[0]
    return await tool.run(args, e), e


async def err_of(args):
    e, log = env()
    with pytest.raises(ToolErr) as x:
        await tool.run(args, e)
    return x.value.token, e, log


async def test_t14_svg_happy():
    r, e = await call({"filename": "logo", "ext": "svg", "content": OK_SVG})
    assert e.tctx.sink.files == [("logo.svg", OK_SVG.encode())]
    assert r.ok and r.content == f"posted logo.svg, {len(OK_SVG.encode())} bytes"
    assert r.data == {"file": "logo.svg", "size": len(OK_SVG.encode()), "message_id": 77}


async def test_default_stem():
    r, e = await call({"ext": "py", "content": "print(1)"})
    assert e.tctx.sink.files[0][0] == "file.py"


@pytest.mark.parametrize("stem", ["../x", ".x", "con", "NUL", "com1", "a" * 61, "a b", "a.b", ""])
async def test_t15_bad_stems(stem):
    tok, e, _ = await err_of({"filename": stem, "ext": "txt", "content": "x"})
    assert tok == "file_bad_name" and not e.tctx.sink.files


async def test_t15_bad_ext_handler_and_schema():
    assert (await err_of({"ext": "exe", "content": "x"}))[0] == "file_bad_ext"
    assert "exe" not in tool.SPEC["parameters"]["properties"]["ext"]["enum"]


async def test_t16_size_and_empty(monkeypatch):
    assert (await err_of({"ext": "txt", "content": "a" * 100_001}))[0] == "file_too_large"
    called = []
    monkeypatch.setattr(tool.expat, "ParserCreate", lambda *a, **k: called.append(1))
    assert (await err_of({"ext": "svg", "content": "a" * 100_001}))[0] == "file_too_large" and not called  # G1T080-08
    for c in ("   \n", "\x07‮﻿"):
        assert (await err_of({"ext": "txt", "content": c}))[0] == "file_empty"
    assert (await err_of({"ext": "txt", "content": 5}))[0] == "file_too_large"


async def test_svg_refusals_through_run_post_nothing():
    tok, e, _ = await err_of({"ext": "svg", "content": BYPASS["xhtml script"]})
    assert tok == "file_active_content" and not e.tctx.sink.files
    assert (await err_of({"ext": "svg", "content": "hello"}))[0] == "file_content_mismatch"


async def test_t18_hygiene():
    c = "a‮b﻿c\r\nd\x07e " + SECRET + " สวัสดี‍"
    r, e = await call({"ext": "txt", "content": c})
    out = e.tctx.sink.files[0][1].decode()
    assert out == "abc\nde *** สวัสดี‍" or (SECRET not in out and "‮" not in out and "\r" not in out and "สวัสดี" in out)
    assert "﻿" not in out and "\x07" not in out


async def test_sink_exception_propagates():
    class Boom:
        async def send_file(self, *a, **k): raise RuntimeError("x")
    e = NS(tctx=NS(sink=Boom()), app=NS(log=Log()))
    with pytest.raises(RuntimeError):
        await tool.run({"ext": "txt", "content": "x"}, e)


async def test_t21_log_has_no_markers():
    e, log = env()
    await tool.run({"filename": "PLANTEDSTEM", "ext": "txt", "content": "PLANTED-CONTENT"}, e)
    with pytest.raises(ToolErr):
        await tool.run({"filename": "PLANTEDSTEM", "ext": "svg", "content": "PLANTED-CONTENT"}, e)
    with pytest.raises(ToolErr):
        await tool.run({"filename": "PLANTEDSTEM", "ext": "zzz", "content": "PLANTED-CONTENT"}, e)
    recs = log.ev("tools.file")
    assert [r["error"] for r in recs] == [None, "file_content_mismatch", "file_bad_ext"] and recs[2]["ext"] == "invalid"
    assert not any(m in repr(r) for r in log.recs for m in ("PLANTED",))


def test_g1t080_04_exts_frozen_and_untainted():
    assert tool.EXTS == ("svg", "html", "css", "js", "ts", "py", "json", "csv", "md", "txt", "xml", "yaml")
    assert not set("exe bat cmd ps1 sh command hta vbs jar lnk scr reg desktop xhtml svgz shtml".split()) & set(tool.EXTS)
    assert untainted("file_send") and not untainted("image_generate")


def test_t19_seed_access_not_in_catalog():
    from core.settings.service import _TOOL_SEEDS
    from core.tools_builtin import loader, access
    assert _TOOL_SEEDS["tools.file.enabled"] == "off" and loader.MODULES["file_send"] == "tools/file/send/tool.py"
    tools, skipped = loader.load()
    assert "file_send" in tools and not skipped
    import tomllib
    row = tomllib.loads((ROOT / "tools/access.toml").read_text())["tools"]["file_send"]
    assert row == {"depts": ["*"]}


def test_t20_fragment_and_personas():
    frag = (ROOT / "prompts/_fragments/images-and-files.md").read_text()
    assert frag.startswith("## Images and files") and "`file_send`" in frag and "image_generate" in frag
    for rel in ("assistant/Praw", "design/Nicha", "marketing/Somo", "product/Pim"):
        head = (ROOT / f"prompts/{rel}.md").read_text().split("---")[1]
        m = re.search(r"^fragments: \[(.*)\]$", head, re.M).group(1).split(", ")
        assert "images-and-files" in m, rel
        if rel != "assistant/Praw":
            assert m[-1] == "design-study" and m[-2] == "library" and m[-3] == "images-and-files"
    for p in ROOT.glob("prompts/*/Fon.md"):
        assert "images-and-files" not in p.read_text().split("---")[1]
    praw = (ROOT / "prompts/assistant/Praw.md").read_text()
    assert "`file_send`" in praw and "ผ่านเครื่องมือเขียนไฟล์ถ้ามี" not in praw


def _old_clean(s):  # the doc_create filter before TASK-080, frozen for the differential test (G1T080-07)
    keep = []
    for c in s:
        cat = unicodedata.category(c)
        if (cat == "Cc" and c not in "\n\t") or cat == "Cs" or c in "￾￿" or (cat == "Cf" and c not in "​‌‍"):
            continue
        keep.append(c)
    return mask_secrets("".join(keep))


def test_g1t080_07_clean_text_equals_old_clean():
    corpus = ["สวัสดี", "👩‍💻", "a‮b", "﻿x", "a￾b￿", "a\ud800b", "l1\r\nl2", "k " + SECRET, "tab\tnl\n\x00\x1f\x7f\u0085"]
    assert all(clean_text(s) == _old_clean(s) for s in corpus)
    from tools.doc.create import tool as doc  # noqa: PLC0415
    assert all(doc.clean(s) == clean_text(s) for s in corpus)
    with pytest.raises(ToolErr) as e:
        doc.clean(5)
    assert e.value.token == "doc_content_mismatch"


# ---- T-11 adapter
class _Models:
    def __init__(self): self.kw = None

    async def generate_content(self, **kw):
        self.kw = kw
        return NS(candidates=[NS(content=NS(parts=[NS(inline_data=NS(data=b"IMG"))]), finish_reason=None)], prompt_feedback=None)


def _adapter():
    m = _Models()
    a = A.GoogleAdapter(api_token="k", client=NS(aio=NS(models=m)))
    return a, m


async def test_t11_adapter_with_image():
    a, m = _adapter()
    assert await a.generate_image(model="m", prompt="P", aspect=None, timeout_s=50, image=b"RAW", mime="image/png") == b"IMG"
    c = m.kw["contents"]
    assert c[1] == "P" and c[0].inline_data.data == b"RAW" and c[0].inline_data.mime_type == "image/png"
    assert m.kw["config"].image_config is None
    await a.generate_image(model="m", prompt="P", aspect="16:9", timeout_s=50, image=b"RAW", mime="image/png")
    assert m.kw["config"].image_config.aspect_ratio == "16:9"


async def test_t11_adapter_without_image():
    a, m = _adapter()
    await a.generate_image(model="m", prompt="P", aspect="1:1", timeout_s=50)
    assert m.kw["contents"] == "P" and m.kw["config"].image_config.aspect_ratio == "1:1"
