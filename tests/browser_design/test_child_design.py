"""browser_chrome child, design action, with fake Playwright objects (TASK-077 spec 3.1, 5.2; Gate 1 G1T077-01/02)."""
import base64
import importlib.util
import json
from pathlib import Path

import pytest

from core.config import PROJECT_ROOT

sp = importlib.util.spec_from_file_location("chrome_child_ut", PROJECT_ROOT / "tools/browser/chrome/child.py")
child = importlib.util.module_from_spec(sp)
sp.loader.exec_module(child)

JPG = b"\xff\xd8\xff\xe0" + b"j" * 30
ROLE = {"family": "Arial", "size": "48px", "weight": "700", "lh": "56px", "color": "#ff5a1f", "ls": "normal", "transform": "none"}
DESIGN = {"v": 1, "viewport": {"w": 1280, "h": 800}, "doc": {"h": 900, "lang": "en"},
          "layout": {"landmarks": {"main": 1}, "containers": [{"sel": "div.grid", "display": "grid", "dir": "row", "cols": 3, "colsTpl": "1fr 1fr 1fr",
                                                                 "gap": "24px", "maxW": "1200px", "x": 0, "y": 10, "w": 1200, "h": 80, "kids": 3}],
                     "maxContentW": 1200, "breakpoints": ["(max-width: 768px)"]},
          "style": {"colors": [{"v": "#ff5a1f", "use": "bg", "n": 2}], "fonts": [{"family": "Arial", "size": "16px", "weight": "400", "lh": "24px", "n": 4}],
                    "roles": {"h1": ROLE, "h2": ROLE, "h3": ROLE}, "radii": [{"v": "12px", "n": 1}], "shadows": [], "spacing": [{"px": 8, "n": 3}],
                    "vars": [{"k": "--brand", "v": "#ff5a1f"}]},
          "motion": {"running": [], "keyframes": [{"name": "fadeUp", "steps": 2, "props": ["opacity", "transform"]}], "transitions": [], "hover": [],
                     "scroll": {"timeline": 0, "libs": ["aos"], "markers": 2}, "sheetsBlocked": 0}}


class Ctx:
    def __init__(self, b, kw): self.b, self.kw, self.routes, self.pages, self.handlers = b, kw, [], [], {}
    def route(self, pat, fn): self.routes.append((pat, fn))
    def on(self, ev, fn): self.handlers[ev] = fn
    def new_page(self):
        p = Page(self.b, self)
        self.pages.append(p)
        return p


class Page:
    def __init__(self, b, ctx, url="about:blank"):
        self.b, self.ctx, self.url_, self.gotos, self.html, self.media = b, ctx, url, [], None, None

    @property
    def url(self): return "https://other.example/moved" if self.ctx.kw.get("viewport", {}).get("width") == 1280 and self.gotos else self.url_

    def goto(self, url, **kw):
        self.gotos.append((url, kw))
        self.url_ = url
        if self.b.fail_mobile and self.ctx.kw.get("is_mobile"):
            raise RuntimeError("mobile boom")
        return type("R", (), {"status": 200})()

    def evaluate(self, js, arg=None):
        self.b.evals.append((js, arg))
        if js == child.EXTRACT_CALL:
            return self.b.extract(self, arg)
        if js == child.COUNT_JS:
            return json.dumps(self.b.counts.pop(0))
        return False  # bot check

    def screenshot(self, path, **kw):
        Path(path).write_bytes(JPG)

    def set_content(self, html): self.html = html
    def title(self): return "Evil <title>"
    def wait_for_timeout(self, ms): pass
    def wait_for_load_state(self, *a, **k): pass
    def emulate_media(self, **kw): self.media = kw


class Browser:
    def __init__(self, extract=None):
        self.ctxs, self.evals, self.fail_mobile = [], [], False
        self.counts = [{"anims": 3, "trans": 2}, {"anims": 0, "trans": 0}]
        self.extract = extract or (lambda page, arg: json.dumps([{"name": "fadeUp", "type": "CSSAnimation", "dur": 600, "delay": 100, "easing": "ease", "iter": "1",
                                                                    "target": "main.hero", "props": ["opacity"]}] if arg == "anims" else DESIGN))

    def new_context(self, **kw):
        c = Ctx(self, kw)
        self.ctxs.append(c)
        return c


def run(b, tmp_path, **cfg):
    page = child._context(b, {"width": 1280, "height": 800}).new_page()
    return child._design(b, page, {"url": "https://example.com/start", "out_dir": str(tmp_path), "wait_ms": 10, **cfg}, TimeoutError)


def test_design_output_shape_and_values(tmp_path):
    b = Browser()
    o = run(b, tmp_path)
    d = o["design"]
    assert o["ok"] and o["sheet"] == "sheet.jpg" and (tmp_path / "sheet.jpg").exists() and o["title"] == "Evil <title>"
    assert d["motion"]["onLoad"][0]["dur"] == 600 and d["motion"]["reducedMotion"] == {"before": {"anims": 3, "trans": 2}, "after": {"anims": 0, "trans": 0}}
    assert d["style"]["roles"]["h1"]["size"] == "48px" and d["layout"]["mobile"]["layout"]["containers"][0]["cols"] == 3
    assert child.clean(d) == d  # idempotent: the host runs it again


def test_all_three_contexts_get_the_full_hardening(tmp_path):  # G1T077-02a
    b = Browser()
    run(b, tmp_path)
    assert len(b.ctxs) == 3
    for kw in (b.ctxs[1].kw, b.ctxs[2].kw, b.ctxs[0].kw):
        assert kw["accept_downloads"] is False and kw["service_workers"] == "block" and kw["permissions"] == [] and kw["geolocation"] is None
        assert kw["ignore_https_errors"] is False and kw["bypass_csp"] is False
    _, mobile, compose = b.ctxs
    assert mobile.kw["is_mobile"] and mobile.kw["has_touch"] and mobile.kw["device_scale_factor"] == 1 and mobile.kw["viewport"] == {"width": 390, "height": 844}
    assert compose.kw["java_script_enabled"] is False and compose.kw["offline"] is True
    assert mobile.kw["java_script_enabled"] is True and "offline" not in mobile.kw
    assert all(c.routes and "page" in c.handlers for c in b.ctxs)


def test_routes_allow_only_the_right_schemes():
    class Route:
        def __init__(self, url): self.request, self.act = type("Q", (), {"url": url})(), None
        def continue_(self): self.act = "go"
        def abort(self): self.act = "no"
    b = Browser()
    full, compose = child._context(b, {"width": 1}), child._context(b, {"width": 1}, compose=True)
    for ctx, want in ((full, {"https://x/": "go", "data:image/png;base64,AA": "go", "blob:https://x/1": "go", "http://x/": "no", "file:///etc/passwd": "no"}),
                      (compose, {"https://x/": "no", "data:text/css,a": "go", "http://x/": "no", "blob:x": "no"})):
        for u, act in want.items():
            r = Route(u)
            ctx.routes[0][1](r)
            assert r.act == act, (u, r.act)


def test_mobile_opens_the_vetted_url_not_page_url(tmp_path):  # G1T077-02b
    b = Browser()
    run(b, tmp_path)
    assert b.ctxs[0].pages[0].gotos[0][0] == "https://example.com/start"
    assert b.ctxs[1].pages[0].gotos[0][0] == "https://example.com/start"  # desktop page.url moved elsewhere
    assert b.ctxs[0].pages[0].url == "https://other.example/moved"


def test_mobile_failure_gives_null_layout_and_the_call_succeeds(tmp_path):
    b = Browser()
    b.fail_mobile = True
    o = run(b, tmp_path)
    assert o["ok"] and o["design"]["layout"]["mobile"] is None
    assert "mobile 390" in b.ctxs[2].pages[0].html


def test_compose_html_is_fixed_template_with_no_http_and_no_page_strings():  # G1T077-02c
    html = child.compose_html(JPG, JPG, [JPG] * 4)
    assert "http" not in html and "<script" not in html.lower() and html.count("data:image/jpeg;base64,") == 6
    assert base64.b64encode(JPG).decode() in html
    assert "http" not in child.compose_html(JPG, None, [JPG] * 4)


def test_page_that_answers_with_junk_or_huge_strings_fails_closed(tmp_path):  # G1T077-01a
    for reply in ("x" * 70000, 123, None, {"v": 1}, "not json", "[]", '{"v":1}' + " " * 70000):
        b = Browser(extract=lambda page, arg, r=reply: r)
        with pytest.raises(ValueError, match="design_extract_failed"):
            run(b, tmp_path)


def test_page_that_overrides_json_parse_or_stringify_gets_no_unknown_keys(tmp_path):
    evil = json.dumps({"v": 1, "evil": "x" * 150, "style": {"evil": 1}, "layout": {}})
    b = Browser(extract=lambda page, arg: json.dumps([]) if arg == "anims" else evil)
    d = run(b, tmp_path)["design"]
    assert "evil" not in json.dumps(d) and d["v"] == 1


def test_throwing_evaluate_is_design_extract_failed_but_crash_stays_a_crash(tmp_path):
    def boom(page, arg): raise RuntimeError("TypeError: x is not a function")
    with pytest.raises(ValueError, match="design_extract_failed"):
        run(Browser(extract=boom), tmp_path)

    def dead(page, arg): raise RuntimeError("Target crashed")
    with pytest.raises(RuntimeError, match="crashed"):
        run(Browser(extract=dead), tmp_path)


@pytest.mark.parametrize("mutate", [
    lambda d: d["motion"]["onLoad"].append({"name": "a", "dur": True}) or d,                    # bool where a number is expected
    lambda d: d.update(v="1") or d,
    lambda d: d["layout"]["containers"][0].update(x="3") or d,
    lambda d: d["layout"]["containers"][0].update(w=float("inf")) or d,
    lambda d: d["style"]["colors"][0].update(n=1e9) or d,
    lambda d: d["style"].update(colors={"v": "x"}) or d,
    lambda d: d["style"]["fonts"][0].update(family=7) or d,
    lambda d: d["style"]["roles"].update(h1="x") or d,
    lambda d: d["style"]["fonts"][0].update(size=None) or d,   # null only for cols, maxContentW, layout.mobile
])
def test_clean_rejects_wrong_types(mutate):
    d = json.loads(json.dumps(DESIGN))
    d["motion"].setdefault("onLoad", [])
    with pytest.raises(ValueError, match="design_extract_failed"):
        child.clean(mutate(d))


def test_clean_nulls_depth_strings_and_caps():
    d = json.loads(json.dumps(DESIGN))
    d["layout"]["containers"][0]["cols"] = None
    d["layout"]["maxContentW"] = None
    d["layout"]["mobile"] = None
    d["style"]["fonts"][0]["family"] = "A‮B\ud800C\x00DE" + "z" * 300  # RLO, lone surrogate, NUL, private use
    d["style"]["colors"] = [{"v": "#000000", "use": "bg", "n": i} for i in range(100)]
    d["unknown"] = {"a": 1}
    out = child.clean(d)
    fam = out["style"]["fonts"][0]["family"]
    assert fam.startswith("ABCDE") and len(fam) == 200 and len(out["style"]["colors"]) == 24 and "unknown" not in out
    assert out["layout"]["maxContentW"] is None and out["layout"]["mobile"] is None
    for bad in ({"layout": {"maxContentW": None}, "style": {"fonts": [{"family": None}]}},):
        with pytest.raises(ValueError):
            child.clean(bad)


def test_deep_nesting_is_refused_without_recursion_error(tmp_path):
    o = cur = {}
    for _ in range(200):
        cur["a"] = {}
        cur = cur["a"]
    with pytest.raises(ValueError, match="design_extract_failed"):
        child.clean({"v": 1, "motion": o})
    deep = "[" * 30000 + "]" * 30000  # json.loads itself recurses: must also map to the fixed token
    with pytest.raises(ValueError, match="design_extract_failed"):
        run(Browser(extract=lambda page, arg: deep), tmp_path)


def test_over_32k_after_clean_is_refused_never_truncated():
    d = json.loads(json.dumps(DESIGN))
    d["style"]["vars"] = [{"k": "--v", "v": "y" * 200} for _ in range(60)]
    d["motion"]["transitions"] = [{"sel": "s" * 80, "prop": "p" * 60, "dur": "d" * 40, "easing": "e" * 60, "delay": "1s", "n": 1}] * 40
    d["motion"]["hover"] = [{"sel": "h" * 120, "props": ["transform"] * 6}] * 30
    d["motion"]["keyframes"] = [{"name": "n" * 60, "steps": 3, "props": ["opacity"] * 8}] * 30
    d["style"]["fonts"] = [{"family": "f" * 60, "size": "1" * 20, "weight": "w" * 20, "lh": "l" * 20, "n": 1}] * 16
    with pytest.raises(ValueError, match="design_extract_failed"):
        child.clean(d)


def test_raw_result_limit_is_exactly_64_kib_before_parsing(tmp_path):  # G1T077-01a boundary (a mutant with a larger MAX_RAW survived the 70000-char cases)
    base = json.dumps(DESIGN)

    def ext(n): return lambda page, arg: json.dumps([]) if arg == "anims" else base + " " * (n - len(base))
    assert run(Browser(extract=ext(65536)), tmp_path)["design"]["v"] == 1
    with pytest.raises(ValueError, match="design_extract_failed"):
        run(Browser(extract=ext(65537)), tmp_path)


def test_clean_huge_integer_is_rejected_not_crash():  # G2T077-01: math.isfinite(10**400) raises OverflowError
    d = json.loads(json.dumps(DESIGN))
    d["motion"].setdefault("onLoad", [])
    d["viewport"]["w"] = 10 ** 400
    with pytest.raises(ValueError, match="design_extract_failed"):
        child.clean(d)
