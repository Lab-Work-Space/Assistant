"""browser_chrome child (spec r2 4.2, 16, G062-11). Runs under the venv python `-I -B` in the sandbox with public_web egress.
stdin: one JSON line {url, action, wait_ms, full_page, offset, max_chars, token, port, out_dir, describe}; the proxy port comes from
HTTPS_PROXY (set by the sandbox wrapper), `port` is the fallback. The token travels only via stdin and the Playwright API.
stdout: last line {ok, status, final_url, title, text, total, end, links, shot, shot_v} or {ok: false, error: <fixed token>}."""
import json
import os
import sys
from urllib.parse import urlsplit

ARGS = ["--proxy-bypass-list=<-loopback>", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", "--disable-gpu", "--mute-audio",
        "--no-first-run", "--disable-extensions", "--disable-sync", "--disable-background-networking", "--disable-component-update",
        "--disable-breakpad", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--js-flags=--jitless", "--in-process-gpu"]
MAX_TEXT, MAX_SHOT, MAX_VIS = 2_000_000, 8 << 20, 5 << 20


def launch(pw, cfg: dict, env: dict):
    """-> (browser, page). Shared with the live tests, which drive the same hardened context."""
    proxy = {"server": f"http://127.0.0.1:{cfg['port']}", "username": "tool", "password": cfg["token"]}
    b = pw.chromium.launch(headless=True, proxy=proxy, chromium_sandbox=False, downloads_path=os.path.join(env["TMPDIR"], "dl"),
                           args=ARGS, env=env)
    ctx = b.new_context(accept_downloads=False, service_workers="block", permissions=[], geolocation=None, java_script_enabled=True,
                        viewport={"width": 1280, "height": 800}, locale="th-TH", ignore_https_errors=False, bypass_csp=False)
    ctx.route("**/*", lambda route: route.continue_() if urlsplit(route.request.url).scheme in ("https", "data", "blob") else route.abort())
    ctx.on("page", lambda p: p.close() if len(ctx.pages) > 1 else None)  # popups; the first page is ours
    return b, ctx.new_page()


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
