"""B6 off-host backup. `python -m core.db.offsite` encrypts the newest daily DB and knowledge backups with gpg
(symmetric AES256, passphrase on stdin only) and uploads them to Google Drive using the MCP Google user credentials.
Exit 0 ok, 2 refusal/failure (code on stderr, never a message or secret)."""
import glob
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from core.config import load_env_file
from core.functions.logs.masking import mask_secrets

log = logging.getLogger(__name__)
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
MARK = "employee_offsite"
KEEP = 14
FOLDER_MIME = "application/vnd.google-apps.folder"
KINDS = ("daily-*.db", "knowledge-*.tar.gz")
_ID = re.compile(r"[A-Za-z0-9_-]{5,128}")


class OffsiteError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def newest(backups_dir: str) -> list[str]:
    """Newest file per kind (names embed a sortable UTC timestamp)."""
    return [max(m) for k in KINDS if (m := glob.glob(os.path.join(backups_dir, k)))]


def gpg_encrypt(argv: list[str], passphrase: str) -> None:
    with tempfile.TemporaryDirectory() as home:  # no HOME needed (ProtectHome=yes); passphrase never in argv/env
        env = {"PATH": "/usr/bin:/bin", "GNUPGHOME": home, "LC_ALL": "C"}
        r = subprocess.run(argv, input=(passphrase + "\n").encode(), env=env, capture_output=True, timeout=600)
    if r.returncode != 0:
        raise OffsiteError("gpg_failed")


def http(method, url, headers=None, body=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:  # nosec: https URLs only (constants above)
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def _call(h, method, url, token, body=None, ctype=None):
    hd = {"Authorization": "Bearer " + token}
    if ctype:
        hd["Content-Type"] = ctype
    st, data = h(method, url, hd, body)
    if st >= 300:
        raise OffsiteError(f"drive_http_{st}")
    return json.loads(data) if data else {}


def _token(h, env, cred_dir) -> str:
    files = [f for f in sorted(glob.glob(os.path.join(cred_dir, "*.json"))) if not f.endswith("oauth_states.json")]
    if len(files) != 1:  # G2T090-03: two signed-in accounts must not pick one by file name order
        raise OffsiteError("credentials_ambiguous" if files else "no_credentials")
    with open(files[0]) as f:
        c = json.load(f)
    form = urllib.parse.urlencode({
        "client_id": env.get("MCP_GOOGLE_OAUTH_CLIENT_ID") or c.get("client_id", ""),
        "client_secret": env.get("MCP_GOOGLE_OAUTH_CLIENT_SECRET") or c.get("client_secret", ""),
        "refresh_token": c.get("refresh_token", ""), "grant_type": "refresh_token"}).encode()
    st, data = h("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, form)
    if st != 200 or not (t := json.loads(data).get("access_token")):
        raise OffsiteError("token_refresh_failed")
    return t


def _list(h, token, q):  # shortcut: first page only (1000), enough for 2 kinds x 14 files
    url = API + "?" + urllib.parse.urlencode({"q": q, "pageSize": 1000, "fields": "files(id,name,mimeType,appProperties)"})
    return _call(h, "GET", url, token).get("files", [])


def _folder(h, token, env) -> str:
    fid = env.get("BACKUP_DRIVE_FOLDER_ID", "")
    if fid:
        if not _ID.fullmatch(fid):
            raise OffsiteError("bad_folder_id")
        return fid
    q = f"name = 'employee-backups' and mimeType = '{FOLDER_MIME}' and 'root' in parents and trashed = false"
    found = [f for f in _list(h, token, q) if f.get("name") == "employee-backups" and f.get("mimeType") == FOLDER_MIME]
    if found:
        return found[0]["id"]
    made = _call(h, "POST", API, token, json.dumps({"name": "employee-backups", "mimeType": FOLDER_MIME}).encode(),
                 "application/json")["id"]
    log.info("offsite.folder_created id=%s (set BACKUP_DRIVE_FOLDER_ID)", made)
    return made


def _upload(h, token, folder, name, path):
    meta = json.dumps({"name": name, "parents": [folder], "appProperties": {MARK: "1"}}).encode()
    b = "employee-offsite-boundary-7f3a"
    with open(path, "rb") as f:  # shortcut: whole file in memory; fine below ~100 MB under MemoryMax=256M
        data = f.read()
    body = (f"--{b}\r\nContent-Type: application/json\r\n\r\n".encode() + meta +
            f"\r\n--{b}\r\nContent-Type: application/octet-stream\r\n\r\n".encode() + data + f"\r\n--{b}--".encode())
    _call(h, "POST", UPLOAD + "?uploadType=multipart", token, body, f"multipart/related; boundary={b}")


def run(env, h=http, gpg=gpg_encrypt) -> int:
    try:
        pw = env.get("BACKUP_PASSPHRASE", "")
        if len(pw) < 16:
            raise OffsiteError("passphrase_missing_or_short")
        data_dir = os.path.dirname(env.get("DATABASE_PATH", ""))
        if not data_dir:
            raise OffsiteError("database_path_unset")
        srcs = newest(os.path.join(data_dir, "backups"))
        if not srcs:
            raise OffsiteError("no_backups")
        token = _token(h, env, os.path.join(data_dir, "mcp", "google", "credentials"))
        folder = _folder(h, token, env)
        have = [f for f in _list(h, token, f"'{folder}' in parents and trashed = false")
                if f.get("name", "").startswith("employee-") and (f.get("appProperties") or {}).get(MARK) == "1"]
        names = {f["name"] for f in have}
        with tempfile.TemporaryDirectory() as tmp:
            for src in srcs:
                name = "employee-" + os.path.basename(src) + ".gpg"
                if name in names:
                    log.info("offsite.skip_exists name=%s", name)
                    continue
                out = os.path.join(tmp, name)
                gpg(["/usr/bin/gpg", "--batch", "--yes", "--symmetric", "--cipher-algo", "AES256", "--pinentry-mode",
                     "loopback", "--passphrase-fd", "0", "-o", out, src], pw)
                _upload(h, token, folder, name, out)
                have.append({"id": "", "name": name})
                log.info("offsite.uploaded name=%s", name)
        for kind in ("employee-daily-", "employee-knowledge-"):
            mine = sorted((f for f in have if f["name"].startswith(kind)), key=lambda f: f["name"], reverse=True)
            for f in mine[KEEP:]:
                _call(h, "DELETE", f"{API}/{f['id']}", token)
                log.info("offsite.pruned name=%s", f["name"])
        return 0
    except (OffsiteError, OSError, ValueError, subprocess.SubprocessError) as e:  # code/type only, never a message
        print(e.code if isinstance(e, OffsiteError) else f"offsite_error:{type(e).__name__}", file=sys.stderr)
        return 2


class _Mask(logging.Filter):
    def filter(self, r):
        r.msg, r.args = mask_secrets(r.getMessage()), None
        return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
    for hd in logging.getLogger().handlers:
        hd.addFilter(_Mask())
    e = dict(os.environ)
    if e.get("EMP_ENV_FILE"):
        load_env_file(e["EMP_ENV_FILE"], e)
    sys.exit(run(e))
