"""browser_chrome child (spec r2 4.2, 16, G062-11). Runs under the venv python `-I -B` in the sandbox with public_web egress.
stdin: one JSON line {url, action (read|screenshot|design), wait_ms, full_page, offset, max_chars, token, port, out_dir, describe}; the proxy port comes from
HTTPS_PROXY (set by the sandbox wrapper), `port` is the fallback. The token travels only via stdin and the Playwright API.
stdout: last line {ok, status, final_url, title, text, total, end, links, shot, shot_v} (design: {ok, status, final_url, title, design, sheet})
or {ok: false, error: <fixed token>}. Module level imports no playwright, so the host can import `clean` (G1T077-01d)."""
import base64
import json
import math
import os
import sys
import time
import unicodedata
from urllib.parse import urlsplit

ARGS = ["--proxy-bypass-list=<-loopback>", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", "--disable-gpu", "--mute-audio",
        "--no-first-run", "--disable-extensions", "--disable-sync", "--disable-background-networking", "--disable-component-update",
        "--disable-breakpad", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--js-flags=--jitless", "--in-process-gpu"]
MAX_TEXT, MAX_SHOT, MAX_VIS = 2_000_000, 8 << 20, 5 << 20


def _context(b, viewport: dict, mobile: bool = False, js: bool = True, compose: bool = False):
    """One hardened context (G1T077-02): the same options for desktop, mobile and compose. compose = JS off, offline, data: only."""
    kw = dict(accept_downloads=False, service_workers="block", permissions=[], geolocation=None, java_script_enabled=js and not compose,
              viewport=viewport, locale="th-TH", ignore_https_errors=False, bypass_csp=False)
    if mobile:
        kw.update(is_mobile=True, has_touch=True, device_scale_factor=1)
    if compose:
        kw["offline"] = True
    ctx = b.new_context(**kw)
    ok = ("data",) if compose else ("https", "data", "blob")
    ctx.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).scheme in ok else route.abort())
    ctx.on("page", lambda p: p.close() if len(ctx.pages) > 1 else None)  # popups; the first page is ours
    return ctx


def launch(pw, cfg: dict, env: dict):
    """-> (browser, page). Shared with the live tests, which drive the same hardened context."""
    proxy = {"server": f"http://127.0.0.1:{cfg['port']}", "username": "tool", "password": cfg["token"]}
    b = pw.chromium.launch(headless=True, proxy=proxy, chromium_sandbox=False, downloads_path=os.path.join(env["TMPDIR"], "dl"),
                           args=ARGS, env=env)
    return b, _context(b, {"width": 1280, "height": 800}).new_page()


# ---- design action (TASK-077, spec 3.1, 5.2, 5.3; Gate 1 G1T077-01/02). The page script is fixed; the page's answer is untrusted.
# EXTRACT_JS is spec 5.3 VERBATIM except that the mode is an argument (G1T077-01: not window.__dsMode, which a page could set).
EXTRACT_JS = r'''(mode) => {
  const vw = innerWidth, M = () => new Map(), inc = (m, k) => m.set(k, (m.get(k) || 0) + 1);
  const top = (m, n, f) => [...m].sort((a, b) => b[1] - a[1]).slice(0, n).map(([k, c]) => f(k, c));
  const hex = c => { const m = /^rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)$/.exec(c); if (!m) return String(c).slice(0, 40);
    const a = m[4] === undefined ? '' : Math.round(+m[4] * 255).toString(16).padStart(2, '0');
    return '#' + [m[1], m[2], m[3]].map(x => (+x).toString(16).padStart(2, '0')).join('') + (a === 'ff' ? '' : a); };
  const sel = e => (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '')).slice(0, 80);
  const font = s => ({family: s.fontFamily.split(',')[0].replace(/["']/g, '').trim().slice(0, 60), size: s.fontSize, weight: s.fontWeight, lh: s.lineHeight});
  const anims = () => document.getAnimations().slice(0, 30).map(a => { const e = a.effect || {}, t = e.getTiming ? e.getTiming() : {}, k = e.getKeyframes ? e.getKeyframes() : [];
    return {name: String(a.animationName || a.transitionProperty || a.id || '').slice(0, 60), type: a.constructor.name.slice(0, 20), dur: Math.round(+t.duration || 0), delay: Math.round(+t.delay || 0),
      easing: String(t.easing || '').slice(0, 60), iter: String(t.iterations).slice(0, 10), target: e.target ? sel(e.target) : '',
      props: [...new Set(k.flatMap(f => Object.keys(f).filter(x => !['offset', 'easing', 'composite', 'computedOffset'].includes(x))))].slice(0, 8)}; });
  if (mode === 'anims') return anims();
  const C = M(), F = M(), R = M(), S = M(), P = M(), T = M(), land = {}, boxes = [];
  for (const e of Array.from(document.querySelectorAll('body *')).slice(0, 3000)) {
    const r = e.getBoundingClientRect(); if (r.width < 1 || r.height < 1) continue;
    const s = getComputedStyle(e); if (s.visibility === 'hidden') continue;
    const t = e.tagName.toLowerCase();
    if (/^(header|nav|main|aside|footer|section|article|form)$/.test(t)) land[t] = (land[t] || 0) + 1;
    if ([...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) { inc(C, hex(s.color) + '|text'); inc(F, JSON.stringify(font(s))); }
    if (s.backgroundColor !== 'rgba(0, 0, 0, 0)') inc(C, hex(s.backgroundColor) + '|bg');
    if (parseFloat(s.borderTopWidth) > 0) inc(C, hex(s.borderTopColor) + '|border');
    if (s.borderRadius !== '0px') inc(R, s.borderRadius.slice(0, 40));
    if (s.boxShadow !== 'none') inc(S, s.boxShadow.slice(0, 120));
    for (const k of ['marginTop', 'marginBottom', 'paddingTop', 'paddingLeft', 'rowGap', 'columnGap']) { const v = Math.round(parseFloat(s[k])); if (v > 0 && v < 400) inc(P, v); }
    if (s.transitionDuration.split(',').some(d => parseFloat(d) > 0))
      inc(T, JSON.stringify({sel: sel(e), prop: s.transitionProperty.slice(0, 60), dur: s.transitionDuration.slice(0, 40), easing: s.transitionTimingFunction.slice(0, 60), delay: s.transitionDelay.slice(0, 40)}));
    if (/(grid|flex)$/.test(s.display) && r.width >= vw * 0.3 && boxes.length < 40)
      boxes.push({sel: sel(e), display: s.display, dir: s.flexDirection.slice(0, 16), cols: s.display.endsWith('grid') ? s.gridTemplateColumns.split(' ').length : null,
        colsTpl: s.gridTemplateColumns.slice(0, 120), gap: s.gap.slice(0, 40), maxW: s.maxWidth.slice(0, 20), x: Math.round(r.x), y: Math.round(r.y + scrollY), w: Math.round(r.width), h: Math.round(r.height), kids: e.childElementCount});
  }
  const roles = {};
  for (const [k, q] of [['h1', 'h1'], ['h2', 'h2'], ['h3', 'h3'], ['body', 'p'], ['button', 'button,[role=button]'], ['link', 'a[href]']]) {
    const e = document.querySelector(q); if (!e) continue; const s = getComputedStyle(e);
    roles[k] = {...font(s), color: hex(s.color), ls: s.letterSpacing.slice(0, 20), transform: s.textTransform.slice(0, 20)}; }
  const vars = [], kf = [], hover = [], bps = new Set(); let blocked = 0, timeline = 0;
  const walk = rules => { for (const r of rules) {
    if (r.type === 1) { const st = r.style;
      if (/^(:root|html)$/.test(r.selectorText)) for (const p of st) if (p.startsWith('--') && vars.length < 60) vars.push({k: p.slice(0, 60), v: st.getPropertyValue(p).trim().slice(0, 80)});
      if (/:hover|:focus/.test(r.selectorText) && hover.length < 30) { const ps = [...st].filter(p => /^(transform|opacity|box-shadow|color|background|scale|translate|filter)/.test(p)).slice(0, 6); if (ps.length) hover.push({sel: r.selectorText.slice(0, 120), props: ps}); }
      if (st.getPropertyValue('animation-timeline') || st.getPropertyValue('view-timeline-name')) timeline++; }
    else if (r.type === 7 && kf.length < 30) kf.push({name: r.name.slice(0, 60), steps: r.cssRules.length, props: [...new Set([...r.cssRules].flatMap(x => [...x.style]))].slice(0, 8)});
    else if (r.type === 4) { (r.conditionText.match(/\((?:min|max)-width:\s*[\d.]+(?:px|em|rem)\)/g) || []).forEach(x => bps.size < 12 && bps.add(x)); walk(r.cssRules); }
    else if (r.cssRules) walk(r.cssRules); } };
  for (const sh of document.styleSheets) { try { walk(sh.cssRules); } catch (e) { blocked++; } }
  const libs = [['gsap', !!window.gsap], ['scrolltrigger', !!window.ScrollTrigger], ['aos', !!document.querySelector('[data-aos]')], ['lottie', !!(window.lottie || window.bodymovin)],
    ['framer', !!document.querySelector('[data-framer-name],[data-framer-component-type]')], ['lenis', !!window.Lenis], ['swiper', !!window.Swiper]].filter(x => x[1]).map(x => x[0]);
  return {v: 1, viewport: {w: vw, h: innerHeight}, doc: {h: document.documentElement.scrollHeight, lang: (document.documentElement.lang || '').slice(0, 16)},
    layout: {landmarks: land, containers: boxes, maxContentW: Math.max(0, ...boxes.map(b => parseFloat(b.maxW) || 0)) || null, breakpoints: [...bps]},
    style: {colors: top(C, 24, (k, n) => ({v: k.split('|')[0], use: k.split('|')[1], n})), fonts: top(F, 16, (k, n) => ({...JSON.parse(k), n})), roles,
      radii: top(R, 10, (v, n) => ({v, n})), shadows: top(S, 8, (v, n) => ({v, n})), spacing: top(P, 16, (px, n) => ({px, n})), vars},
    motion: {running: anims(), keyframes: kf, transitions: top(T, 40, (k, n) => ({...JSON.parse(k), n})), hover,
      scroll: {timeline, libs, markers: document.querySelectorAll('[data-aos],[data-scroll],[data-animate]').length}, sheetsBlocked: blocked}};
}'''
# The page returns a string (a page can override built-ins and lie: the child bounds it by bytes, then by exact shape).
EXTRACT_CALL = "(mode) => JSON.stringify((" + EXTRACT_JS + ")(mode))"
COUNT_JS = ("() => JSON.stringify({anims: document.getAnimations().length, trans: [...document.querySelectorAll('body *')].slice(0, 3000)"
            ".filter(e => getComputedStyle(e).transitionDuration.split(',').some(d => parseFloat(d) > 0)).length})")
MAX_RAW, MAX_DESIGN, MAX_DEPTH = 65536, 32768, 6
_BAD = ("Cc", "Cf", "Cs", "Co", "Cn")


def _s(n: int = 200):
    def f(v):
        if type(v) is not str:
            raise ValueError("design_extract_failed")
        return "".join(c for c in v if unicodedata.category(c) not in _BAD)[:n]
    return f


def _n(null: bool = False):
    def f(v):
        if v is None and null:
            return None
        if type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e7:  # bool is not a number here
            raise ValueError("design_extract_failed")
        return v
    return f


def _d(shape: dict):
    def f(v):
        if type(v) is not dict:
            raise ValueError("design_extract_failed")
        return {k: g(v[k]) for k, g in shape.items() if k in v}  # unknown keys are dropped
    return f


def _l(item, cap: int = 60):
    def f(v):
        if type(v) is not list:
            raise ValueError("design_extract_failed")
        return [item(x) for x in v[:cap]]
    return f


_FONT = {"family": _s(), "size": _s(), "weight": _s(), "lh": _s()}
_ANIM = _d({"name": _s(), "type": _s(), "dur": _n(), "delay": _n(), "easing": _s(), "iter": _s(), "target": _s(), "props": _l(_s())})
_COUNT = _d({"anims": _n(), "trans": _n()})
_DOC = _d({"h": _n(), "lang": _s()})


def _layout(containers_cap: int) -> dict:
    return {"landmarks": _d({t: _n() for t in ("header", "nav", "main", "aside", "footer", "section", "article", "form")}),
            "containers": _l(_d({"sel": _s(), "display": _s(), "dir": _s(), "cols": _n(True), "colsTpl": _s(), "gap": _s(), "maxW": _s(),
                                 "x": _n(), "y": _n(), "w": _n(), "h": _n(), "kids": _n()}), containers_cap),
            "maxContentW": _n(True), "breakpoints": _l(_s(), 12)}


def _mobile(v):
    return None if v is None else _d({"doc": _DOC, "layout": _d(_layout(20))})(v)


_SHAPE = _d({
    "v": _n(), "viewport": _d({"w": _n(), "h": _n()}), "doc": _DOC,
    "layout": _d({**_layout(40), "mobile": _mobile}),
    "style": _d({"colors": _l(_d({"v": _s(), "use": _s(), "n": _n()}), 24), "fonts": _l(_d({**_FONT, "n": _n()}), 16),
                 "roles": _d({r: _d({**_FONT, "color": _s(), "ls": _s(), "transform": _s()}) for r in ("h1", "h2", "h3", "body", "button", "link")}),
                 "radii": _l(_d({"v": _s(), "n": _n()}), 10), "shadows": _l(_d({"v": _s(), "n": _n()}), 8),
                 "spacing": _l(_d({"px": _n(), "n": _n()}), 16), "vars": _l(_d({"k": _s(), "v": _s()}), 60)}),
    "motion": _d({"onLoad": _l(_ANIM, 30), "running": _l(_ANIM, 30),
                  "keyframes": _l(_d({"name": _s(), "steps": _n(), "props": _l(_s())}), 30),
                  "transitions": _l(_d({"sel": _s(), "prop": _s(), "dur": _s(), "easing": _s(), "delay": _s(), "n": _n()}), 40),
                  "hover": _l(_d({"sel": _s(), "props": _l(_s())}), 30),
                  "scroll": _d({"timeline": _n(), "libs": _l(_s()), "markers": _n()}),
                  "reducedMotion": _d({"before": _COUNT, "after": _COUNT}), "sheetsBlocked": _n()})})


def _depth_ok(o) -> bool:
    """Iterative: a hostile nesting never reaches a recursive function."""
    todo = [(o, 1)]
    while todo:
        x, d = todo.pop()
        if isinstance(x, (dict, list)):
            if d > MAX_DEPTH:
                return False
            todo.extend((c, d + 1) for c in (x.values() if isinstance(x, dict) else x))
    return True


def clean(o) -> dict:
    """The exact spec 5.2 shape (allowlist; wrong types fail closed) or ValueError("design_extract_failed"). Child and host both run it."""
    try:
        if type(o) is not dict or not _depth_ok(o):
            raise ValueError("design_extract_failed")
        out = _SHAPE(o)
        if len(json.dumps(out, separators=(",", ":")).encode()) > MAX_DESIGN:
            raise ValueError("design_extract_failed")
    except (ValueError, TypeError, RecursionError, OverflowError):  # OverflowError: math.isfinite(10**400) (G2T077-01)
        raise ValueError("design_extract_failed") from None
    return out


def _raw(page, js: str, arg=None):
    """evaluate -> parsed JSON. The page returns a string (G1T077-01a); anything else, or over 64 KiB, is design_extract_failed."""
    try:
        r = page.evaluate(js, arg)
    except Exception as e:  # playwright's Error: a throwing page script is a failed extraction, a dead page stays a crash
        if any(w in str(e).lower() for w in ("crash", "closed", "timeout")):
            raise
        raise ValueError("design_extract_failed") from None
    if type(r) is not str or len(r) > MAX_RAW:
        raise ValueError("design_extract_failed")
    try:
        return json.loads(r)
    except (ValueError, RecursionError):
        raise ValueError("design_extract_failed") from None


_PAGE = ("<!doctype html><meta charset=utf-8><style>body{margin:0;background:#fff;font:14px sans-serif;width:1280px}"
         ".r{display:flex}.h{width:50%}.q{width:25%}img{width:100%;display:block;border:1px solid #ccc;box-sizing:border-box}"
         "b{display:block;padding:2px 4px;background:#eee}</style>")


def compose_html(desktop: bytes, mobile: bytes | None, bursts: list[bytes]) -> str:
    """Fixed template; the only variables are base64 JPEGs this child made (G1T077-02c). No title, URL or page string enters it."""
    def cell(cls: str, label: str, b: bytes | None) -> str:
        img = "<img src='data:image/jpeg;base64," + base64.b64encode(b).decode() + "'>" if b else ""
        return f"<div class={cls}><b>{label}</b>{img}</div>"
    top = cell("h", "desktop 1280", desktop) + cell("h", "mobile 390", mobile)
    row = "".join(cell("q", f"{ms} ms", b) for ms, b in zip((0, 250, 600, 1200), bursts))
    return f"{_PAGE}<div class=r>{top}</div><div class=r>{row}</div>"


def _jpeg(page, d: str, name: str, q: int, **kw) -> bytes:
    path = os.path.join(d, name)
    page.screenshot(path=path, type="jpeg", quality=q, timeout=15000, **kw)
    with open(path, "rb") as f:
        return f.read()


def _settle(page, PwTimeout, idle_ms: int, wait_ms: int) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=idle_ms)
    except PwTimeout:
        pass
    page.wait_for_timeout(wait_ms)


def _design(b, page, cfg: dict, PwTimeout) -> dict:
    """-> the stdout object. `b` and `page` are the browser and the desktop page of launch(); errors propagate as in the other actions."""
    d = cfg["out_dir"]
    resp = page.goto(cfg["url"], wait_until="domcontentloaded", timeout=25000)
    on_load = _raw(page, EXTRACT_CALL, "anims")
    t0, bursts = time.monotonic(), []
    for ms in (0, 250, 600, 1200):
        page.wait_for_timeout(max(0, int(ms - (time.monotonic() - t0) * 1000)))
        bursts.append(_jpeg(page, d, f"burst{len(bursts)}.jpg", 60))
    _settle(page, PwTimeout, 3000, min(max(int(cfg.get("wait_ms", 1500)), 0), 5000))
    if page.evaluate("!!(window._cf_chl_opt || document.querySelector('script[src*=\"/cdn-cgi/challenge-platform/\"]'))"):
        raise ValueError("blocked_by_bot_check")  # never solved or bypassed
    design = _raw(page, EXTRACT_CALL, "extract")
    if type(design) is not dict:
        raise ValueError("design_extract_failed")
    desktop = _jpeg(page, d, "desktop.jpg", 75)
    before = _raw(page, COUNT_JS)
    page.emulate_media(reduced_motion="reduce")
    page.wait_for_timeout(300)
    after = _raw(page, COUNT_JS)
    design.setdefault("motion", {})
    if type(design["motion"]) is not dict:
        raise ValueError("design_extract_failed")
    design["motion"].update(onLoad=on_load, reducedMotion={"before": before, "after": after})
    mobile_jpg, mob = None, None
    try:  # a failed mobile pass never fails the call; it always opens the vetted URL, not page.url (G1T077-02b)
        mp = _context(b, {"width": 390, "height": 844}, mobile=True).new_page()
        mp.goto(cfg["url"], wait_until="domcontentloaded", timeout=25000)
        _settle(mp, PwTimeout, 3000, 1000)
        m = _raw(mp, EXTRACT_CALL, "extract")
        mob = {"doc": m.get("doc"), "layout": {k: v for k, v in (m.get("layout") or {}).items() if k != "mobile"}}
        mob = _mobile(mob)  # a mobile answer that is not the exact shape degrades to null; it never fails the call
        mobile_jpg = _jpeg(mp, d, "mobile.jpg", 75)
    except Exception:
        mob = mobile_jpg = None
    if type(design.get("layout")) is not dict:
        raise ValueError("design_extract_failed")
    design["layout"]["mobile"] = mob if mobile_jpg else None
    design = clean(design)
    cp = _context(b, {"width": 1280, "height": 900}, compose=True).new_page()
    cp.set_content(compose_html(desktop, mobile_jpg, bursts))
    _jpeg(cp, d, "sheet.jpg", 70, full_page=True)
    if os.path.getsize(os.path.join(d, "sheet.jpg")) > MAX_VIS:
        raise ValueError("screenshot_too_large")
    return {"ok": True, "status": resp.status if resp else 0, "final_url": page.url, "title": (page.title() or "")[:300],
            "design": design, "sheet": "sheet.jpg"}


def _out(o: dict) -> None:
    sys.stdout.write(json.dumps(o) + "\n")


def _shoot(page, cfg: dict) -> tuple[str, str]:
    """-> (shot file, shot_v file or ''). PNG, else JPEG q70 when over 8 MiB; a smaller JPEG q60 for vision when needed."""
    d = cfg["out_dir"]
    kw = {}
    if cfg.get("full_page"):
        h = int(page.evaluate("Math.min(document.documentElement.scrollHeight, 8000)"))
        kw = {"full_page": True, "clip": {"x": 0, "y": 0, "width": 1280, "height": max(h, 1)}}
    png = os.path.join(d, "shot.png")
    page.screenshot(path=png, type="png", timeout=30000, **kw)
    name, size = "shot.png", os.path.getsize(png)
    if size > MAX_SHOT:
        name = "shot.jpg"
        page.screenshot(path=os.path.join(d, name), type="jpeg", quality=70, timeout=30000, **kw)
        os.unlink(png)
        size = os.path.getsize(os.path.join(d, name))
        if size > MAX_SHOT:
            raise ValueError("screenshot_too_large")
    v = ""
    if cfg.get("describe") and size > MAX_VIS:
        v = "shot_v.jpg"
        page.screenshot(path=os.path.join(d, v), type="jpeg", quality=60, timeout=30000, **kw)
    return name, v


def main() -> None:
    cfg = json.loads(sys.stdin.readline())
    cfg["port"] = urlsplit(os.environ.get("HTTPS_PROXY", "")).port or cfg.get("port")
    if not cfg["port"]:
        return _out({"ok": False, "error": "nav_failed"})
    from playwright.sync_api import Error, TimeoutError as PwTimeout, sync_playwright  # late: only this child imports it (F-R2)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "PYTHONDONTWRITEBYTECODE", "PLAYWRIGHT_BROWSERS_PATH",
                                      "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD") if k in os.environ}
    try:
        with sync_playwright() as pw:
            b, page = launch(pw, cfg, env)
            try:
                if cfg["action"] == "design":
                    return _out(_design(b, page, cfg, PwTimeout))
                resp = page.goto(cfg["url"], wait_until="domcontentloaded", timeout=30000)
                try:
                    page.wait_for_load_state("networkidle", timeout=5000)
                except PwTimeout:
                    pass
                page.wait_for_timeout(min(max(int(cfg.get("wait_ms", 1500)), 0), 10000))
                if page.evaluate("!!(window._cf_chl_opt || document.querySelector('script[src*=\"/cdn-cgi/challenge-platform/\"]'))"):
                    return _out({"ok": False, "error": "blocked_by_bot_check"})  # never solved or bypassed
                o = {"ok": True, "status": resp.status if resp else 0, "final_url": page.url, "title": (page.title() or "")[:300],
                     "text": "", "total": 0, "end": 0, "links": [], "shot": "", "shot_v": ""}
                if cfg["action"] == "screenshot":
                    o["shot"], o["shot_v"] = _shoot(page, cfg)
                else:
                    t = page.inner_text("body", timeout=5000)[:MAX_TEXT]
                    off, mc = int(cfg.get("offset", 0)), int(cfg.get("max_chars", 12000))
                    o.update(text=t[off:off + mc], total=len(t), end=min(off + mc, len(t)))
                    hrefs = page.evaluate("Array.from(document.querySelectorAll('a[href]'), a => a.href).slice(0, 300)")
                    o["links"] = [h for h in hrefs if isinstance(h, str) and h.startswith("https://")][:50]
                _out(o)
            finally:
                b.close()
    except ValueError as e:
        _out({"ok": False, "error": str(e)})
    except PwTimeout:
        _out({"ok": False, "error": "nav_timeout"})
    except Error as e:
        m = str(e).lower()
        _out({"ok": False, "error": "browser_crashed" if "crash" in m or "closed" in m else "nav_failed"})
    except Exception:
        _out({"ok": False, "error": "browser_crashed"})


if __name__ == "__main__":
    main()
