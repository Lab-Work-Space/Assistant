"""Ops watcher (TASK-091): one check per timer tick, posts to the Discord admin channel when something breaks or recovers.
Runs outside the bot (stdlib only, system Python, no app import) so it still reports when the bot or its venv is broken.
It cannot report a dead host or a dead network itself: set WATCH_PING_URL to an outside monitor that alerts when the
pings stop. Fixed text and tokens only: no log line, message or secret is ever posted.
Exit 0 ok, 1 refusal/send failure (type or code on stderr); unsent changes are retried on the next tick."""
import calendar
import glob
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

ENV_FILE = "/etc/employee/employee.env"
STATUS = "/var/lib/employee-deploy-status/deploy-status.json"
BACKUPS = "/var/lib/employee/backups"
HEARTBEAT = "/run/employee/heartbeat"
API = "https://discord.com/api/v10/channels/{}/messages"
HUNG_S, STALE_S, FRESH_S = 600, 26 * 3600, 1800
RESTARTS, HIST = 3, 12  # this many restarts within HIST checks (about an hour) is a crash loop
DEBOUNCE = 2  # checks in a row before a "bad" is posted: a deploy stops the bot for a minute or two
TOKEN = re.compile(r"[a-z_]{1,40}")
NAMES = {"bot": "bot / บอท", "backup": "local backup / backup ในเครื่อง", "offsite": "off-host backup / backup ขึ้น Drive",
         "deploy": "auto-deploy / deploy อัตโนมัติ", "restarts": "bot restarts / การรีสตาร์ตของบอท"}
HINT = {"down": "service is not running / ไม่ทำงาน", "hung": "running but not responding / ค้าง ไม่ตอบสนอง",
        "stale": "no new backup for 26 h / ไม่มี backup ใหม่เกิน 26 ชม.", "failed": "last run failed / รอบล่าสุดล้มเหลว",
        "manual_required": "needs a manual deploy / ต้อง deploy ด้วยมือ",
        "looping": "3 or more restarts within an hour / รีสตาร์ตซ้ำตั้งแต่ 3 ครั้งใน 1 ชม."}
EVENT = {"rolled_back": "rolled back / ย้อนกลับเวอร์ชันเดิม", "paused": "paused / หยุดไว้",
         "failed": "build failed, this commit is skipped / build ไม่ผ่าน ข้าม commit นี้"}
REPEATS = ("manual_required", "not_descendant", "git_failed")  # fail on every deploy tick: the unit check posts them, not the event


def read_env(path=ENV_FILE):
    out = {}
    with open(path) as f:
        for ln in f:
            k, eq, v = ln.strip().removeprefix("export ").partition("=")
            if eq and k.strip() in ("DISCORD_BOT_TOKEN_SYSTEM", "ADMIN_NOTIFY_CHANNEL_ID", "WATCH_PING_URL"):
                out[k.strip()] = v.strip().strip("'\"")
    return out


def show(unit):
    r = subprocess.run(["/usr/bin/systemctl", "show", unit + ".service", "-p",
                        "ActiveState,Result,NRestarts,ExecMainExitTimestamp,ActiveEnterTimestampMonotonic"],
                       capture_output=True, text=True, timeout=20)
    p = dict(ln.split("=", 1) for ln in r.stdout.splitlines() if "=" in ln)
    return p if r.returncode == 0 and p.get("ActiveState") else None


def age(path, now):
    try:
        return now - os.stat(path).st_mtime
    except OSError:  # the bot can write these folders: a bad entry must not stop the other checks
        return float("inf")


def deploy_status(path=STATUS):
    try:
        with open(path) as f:
            d = json.load(f)
        return {k: str(d[k]) for k in ("outcome", "reason", "ts")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def recent(ts, now):
    try:
        return now - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")) < FRESH_S
    except (TypeError, ValueError):
        return False


def job(p):
    """Oneshot unit: "failed", "" (last run ok) or None (running, or not run since boot: keep the last known state)."""
    if p is None or p["ActiveState"] in ("active", "activating", "deactivating"):
        return None
    if p["ActiveState"] == "failed":
        return "failed"
    return "" if p.get("ExecMainExitTimestamp") and p.get("Result") == "success" else None


def checks(show=show, now=None, mono=None, backups=BACKUPS, heartbeat=HEARTBEAT, status=None):
    """-> {key: "" ok | token bad | None unknown}"""
    now, mono = now or time.time(), mono or time.monotonic()
    out, bot = {}, show("employee")
    if bot is None:
        out["bot"] = None
    elif bot["ActiveState"] != "active":
        out["bot"] = "down"
    else:
        up = mono - int(bot.get("ActiveEnterTimestampMonotonic") or 0) / 1e6
        out["bot"] = "hung" if up > HUNG_S and age(heartbeat, now) > HUNG_S else ""
    out["backup"] = job(show("employee-backup"))
    if out["backup"] != "failed":
        ages = [age(f, now) for f in glob.glob(os.path.join(backups, "daily-*.db"))]
        out["backup"] = "stale" if not ages or min(ages) > STALE_S else out["backup"]
    out["offsite"] = job(show("employee-backup-offsite"))
    out["deploy"] = job(show("employee-autodeploy"))
    st = deploy_status() if status is None else status
    # recent: some failures (tree_owner, tree_dirty) write no status, and the old reason would mislead
    if out["deploy"] == "failed" and st.get("outcome") == "failed" and TOKEN.fullmatch(st.get("reason", "")) and recent(st.get("ts"), now):
        out["deploy"] = st["reason"]
    return out, None if bot is None else int(bot.get("NRestarts") or 0), st


def step(state, res, restarts, st):
    """Pure: (old state, results) -> (new state, lines to post). A line appears once per change."""
    hist = state.get("hist", [])
    if restarts is not None:  # counts above the current one are from before a manual start or a reboot
        hist = [n for n in hist if n <= restarts][-HIST:] + [restarts]
    res = {**res, "restarts": None if restarts is None else "looping" if restarts - hist[0] >= RESTARTS else ""}
    new, lines = {"units": {}, "hist": hist, "status_ts": st.get("ts", state.get("status_ts", ""))}, []
    for key, tok in res.items():
        old = state.get("units", {}).get(key, {"n": 0, "bad": False})
        if tok is None:
            new["units"][key] = old
        elif tok == "":
            if old["bad"]:
                lines.append(f"🟢 {NAMES[key]}: back to normal / กลับมาปกติ")
            new["units"][key] = {"n": 0, "bad": False}
        else:
            n = min(old["n"] + 1, DEBOUNCE)
            bad = old["bad"] or n >= DEBOUNCE
            if bad and not old["bad"]:
                lines.append(f"🔴 {NAMES[key]}: {HINT.get(tok, tok)}")
            new["units"][key] = {"n": n, "bad": bad}
    if "status_ts" in state and new["status_ts"] != state["status_ts"] and st.get("outcome") in EVENT and st.get("reason") not in REPEATS:
        why = st["reason"] if TOKEN.fullmatch(st.get("reason", "")) else "unknown"
        lines.append(f"🔴 {NAMES['deploy']}: {EVENT[st['outcome']]} ({why})")
    return new, lines


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # the bot token must never follow a redirect
        return None


def post(env, text):
    ch = env.get("ADMIN_NOTIFY_CHANNEL_ID", "")
    if not re.fullmatch(r"\d{15,20}", ch) or not env.get("DISCORD_BOT_TOKEN_SYSTEM"):
        raise ValueError("env")
    req = urllib.request.Request(API.format(ch), method="POST",
                                 data=json.dumps({"content": text[:1900], "allowed_mentions": {"parse": []}}).encode(),
                                 headers={"Authorization": "Bot " + env["DISCORD_BOT_TOKEN_SYSTEM"], "Content-Type": "application/json",
                                          "User-Agent": "DiscordBot (employee-watch, 1)"})
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=15):
        pass


def ping(url):
    """One GET to the outside monitor: "this host and its network are up". The URL is a secret and is never printed."""
    if not url:
        return
    try:
        if not url.startswith("https://"):
            raise ValueError
        with urllib.request.build_opener(_NoRedirect).open(urllib.request.Request(url, headers={"User-Agent": "employee-watch"}), timeout=10):
            pass
    except Exception as e:  # never stops the local checks
        print(f"watch_ping_failed:{type(e).__name__}:{getattr(e, 'code', '')}", file=sys.stderr)


def load(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def main(state_dir, check=checks, send=None):
    path = os.path.join(state_dir, "state.json")
    new, lines = step(load(path), *check())
    if lines:
        try:
            (send or (lambda t: post(read_env(), t)))(f"**Ops watch** · {socket.gethostname()}\n" + "\n".join(lines))
        except Exception as e:  # type/status only
            print(f"watch_send_failed:{type(e).__name__}:{getattr(e, 'code', '')}", file=sys.stderr)
            return 1  # state not saved: the same change is posted on the next tick
        print(f"watch_posted lines={len(lines)}")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(new, f)
    os.replace(tmp, path)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--test"]:
        post(read_env(), f"**Ops watch** · {socket.gethostname()}\n🟢 test message / ข้อความทดสอบ")
    else:
        rc = main(os.environ["STATE_DIRECTORY"])
        ping(read_env().get("WATCH_PING_URL"))  # last: a slow monitor or a bad env file must not stop the checks (G2T093-04)
        sys.exit(rc)
