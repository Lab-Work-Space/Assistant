"""EXTRACT_JS and the whole child `_design` on the pinned chrome-headless-shell, in plain Playwright (no sandbox, no network: data: URLs).
Marker live_browser; skips without the pins. Runs under the tools venv, which is the only one that has Playwright."""
import base64
import json
import subprocess
from pathlib import Path

import pytest

from core.config import PROJECT_ROOT

pytestmark = pytest.mark.live_browser
PY = PROJECT_ROOT / ".venv-tools" / "bin" / "python"
F1 = (PROJECT_ROOT / "tests/fixtures/design/page.html").read_text()
F1B = F1.replace("</head>", '<link rel="stylesheet" href="https://b.test/x.css"></head>')  # cross-origin: cssRules throws
PARSE = F1.replace("</head>", '<script>JSON.parse = () => ({evil: "x".repeat(150)})</script></head>')
HOP = F1.replace("</head>", '<script>setTimeout(() => { location = "https://other.test/"; }, 50)</script></head>')  # the desktop page leaves the vetted host
LIAR = F1.replace("</head>", "<script>JSON.stringify = () => 'x'.repeat(10 << 20)</script></head>")
RUNNER = r'''
import base64, importlib.util, json, os, sys, tempfile
spec = importlib.util.spec_from_file_location("c", sys.argv[1]); c = importlib.util.module_from_spec(spec); spec.loader.exec_module(c)
from playwright.sync_api import TimeoutError as PwTimeout, sync_playwright
cases, out, reqs, cur = json.loads(sys.stdin.read()), {}, [], [""]
orig = c._context
def logged(b, viewport, **kw):  # the route log of G1T077-02b: every request of every context
    x = orig(b, viewport, **kw)
    tag = "mobile" if kw.get("mobile") else "compose" if kw.get("compose") else "desktop"
    x.on("request", lambda r, tag=tag, n=cur[0]: reqs.append([n, tag, r.url]))
    return x
c._context = logged
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True, args=c.ARGS)
    for name, html in cases.items():
        d = tempfile.mkdtemp()
        cur[0] = name
        url = "data:text/html;base64," + html
        try:
            ctx = c._context(b, {"width": 1280, "height": 800})
            page = ctx.new_page()
            if name == "hop":
                url = "https://a.test/"
                ctx.route("https://a.test/", lambda r: r.fulfill(status=200, content_type="text/html", body=base64.b64decode(html)))
                ctx.route("https://other.test/", lambda r: r.fulfill(status=200, content_type="text/html", body="<p>elsewhere</p>"))
            if name == "f1b":  # served from a fake https origin; the sheet comes from another origin
                url = "https://a.test/"
                ctx.route("https://a.test/", lambda r: r.fulfill(status=200, content_type="text/html", body=base64.b64decode(html)))
                ctx.route("https://b.test/x.css", lambda r: r.fulfill(status=200, content_type="text/css", body=".x{color:red}"))
            o = c._design(b, page, {"url": url, "out_dir": d, "wait_ms": 300}, PwTimeout)
            out[name] = {"ok": True, "design": o["design"], "sheet": os.path.getsize(os.path.join(d, "sheet.jpg")),
                         "magic": open(os.path.join(d, "sheet.jpg"), "rb").read(3).hex()}
        except ValueError as e:
            out[name] = {"ok": False, "error": str(e)}
    b.close()
out["reqs"] = reqs
print(json.dumps(out))
'''


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    from core.tools_builtin import pins
    for n in ("browser", "playwright"):
        if pins.verify(n) is None:
            pytest.skip(f"{n} not installed")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path_factory.mktemp("home")), "PLAYWRIGHT_BROWSERS_PATH": str(PROJECT_ROOT / ".tools" / "ms-playwright"),
           "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"}
    cases = {k: base64.b64encode(v.encode()).decode() for k, v in (("f1", F1), ("f1b", F1B), ("liar", LIAR), ("parse", PARSE), ("hop", HOP))}
    r = subprocess.run([str(PY), "-I", "-c", RUNNER, str(PROJECT_ROOT / "tools/browser/chrome/child.py")], input=json.dumps(cases), env=env,
                       capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_f1_exact_values(live):
    o = live["f1"]
    assert o["ok"], o
    d = o["design"]
    assert o["magic"] == "ffd8ff" and 5000 < o["sheet"] < (5 << 20)
    assert any(c["v"] == "#ff5a1f" for c in d["style"]["colors"])
    assert any(r["v"] == "12px" for r in d["style"]["radii"])
    grid = next(c for c in d["layout"]["containers"] if c["display"] == "grid")
    assert grid["cols"] == 3 and grid["gap"] == "24px" and grid["maxW"] == "1200px"
    on = next(a for a in d["motion"]["onLoad"] if a["name"] == "fadeUp")
    assert on["dur"] == 600 and on["delay"] == 100
    assert any(t["sel"].startswith("div.card") and t["dur"] == "0.2s" for t in d["motion"]["transitions"])
    assert any(h["sel"] == ".card:hover" and h["props"] == ["transform"] for h in d["motion"]["hover"])
    rm = d["motion"]["reducedMotion"]
    assert rm["after"]["anims"] < rm["before"]["anims"]
    assert "aos" in d["motion"]["scroll"]["libs"] and "(max-width: 768px)" in d["layout"]["breakpoints"]
    assert {"h1", "h2", "h3"} <= set(d["style"]["roles"]) and d["style"]["roles"]["h1"]["size"] == "48px"  # G1T077-01 acceptance: roles survive
    assert next(c for c in d["layout"]["mobile"]["layout"]["containers"] if c["display"] == "grid")["cols"] == 1 and d["motion"]["sheetsBlocked"] == 0
    assert any(v["k"] == "--brand" and v["v"] == "#ff5a1f" for v in d["style"]["vars"])


def test_f1b_blocked_sheet_is_counted_and_computed_values_remain(live):
    o = live["f1b"]
    assert o["ok"], o
    assert o["design"]["motion"]["sheetsBlocked"] == 1 and any(c["v"] == "#ff5a1f" for c in o["design"]["style"]["colors"])


def test_page_overriding_json_stringify_with_10mb_is_design_extract_failed(live):
    assert live["liar"] == {"ok": False, "error": "design_extract_failed"}


def test_page_overriding_json_parse_cannot_add_keys(live):
    o = live["parse"]
    assert o["ok"], o
    assert "evil" not in json.dumps(o["design"]) and o["design"]["v"] == 1 and any(c["v"] == "#ff5a1f" for c in o["design"]["style"]["colors"])


def test_mobile_pass_requests_the_vetted_url_even_when_the_page_navigates_away(live):  # G1T077-02b
    hop = [(tag, url) for name, tag, url in live["reqs"] if name == "hop"]
    assert ("desktop", "https://other.test/") in hop, hop  # the page really did leave the host
    mobile = [url for tag, url in hop if tag == "mobile"]
    assert mobile and mobile[0] == "https://a.test/" and not any("other.test" in u for u in mobile), hop
