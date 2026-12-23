"""B6 off-host backup (TASK-090c): fakes only, no network, no real gpg."""
import json
import os
import subprocess

import pytest

from core.db import offsite

PASS = "correct-horse-battery-staple"


class FakeDrive:
    """Minimal Drive: records calls; files = list of dicts (id, name, parents, appProperties)."""

    def __init__(self, files=None):
        self.files, self.calls, self.n = list(files or []), [], 0

    def __call__(self, method, url, headers=None, body=None):
        self.calls.append((method, url, headers or {}, body))
        if url.startswith(offsite.TOKEN_URL):
            return 200, json.dumps({"access_token": "ya29.TOKENVALUE"}).encode()
        if method == "DELETE":
            fid = url.rsplit("/", 1)[1]
            self.files = [f for f in self.files if f["id"] != fid]
            return 204, b""
        if method == "GET":
            return 200, json.dumps({"files": self.files}).encode()
        self.n += 1
        if "multipart" in url:
            meta = json.loads(body.split(b"\r\n\r\n", 2)[1].split(b"\r\n--")[0])
        else:
            meta = json.loads(body)
        self.files.append({"id": f"id{self.n}", "name": meta["name"], "appProperties": meta.get("appProperties", {}),
                           "mimeType": meta.get("mimeType", "")})
        return 200, json.dumps({"id": f"id{self.n}"}).encode()


def fake_gpg(argv, passphrase):
    out = argv[argv.index("-o") + 1]
    with open(out, "wb") as f:
        f.write(b"ENC")
    fake_gpg.seen.append((argv, passphrase))


fake_gpg.seen = []


@pytest.fixture
def env(tmp_path):
    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    for n in ("daily-20260101T000000000000Z.db", "daily-20260102T000000000000Z.db",
              "knowledge-20260101T000000000000Z.tar.gz", "knowledge-20260102T000000000000Z.tar.gz",
              "pre-migrate-20260103T000000000000Z.db"):
        (data / "backups" / n).write_bytes(b"x")
    cd = data / "mcp" / "google" / "credentials"
    cd.mkdir(parents=True)
    (cd / "a@b.json").write_text(json.dumps({"refresh_token": "1//refreshrefreshrefreshrefreshrefresh",
                                             "client_id": "cid", "client_secret": "csecret"}))
    fake_gpg.seen.clear()
    return {"DATABASE_PATH": str(data / "employee.db"), "BACKUP_PASSPHRASE": PASS, "BACKUP_DRIVE_FOLDER_ID": "fold1"}


def test_picks_newest_per_kind(env):
    d = offsite.newest(os.path.join(os.path.dirname(env["DATABASE_PATH"]), "backups"))
    assert [os.path.basename(p) for p in d] == ["daily-20260102T000000000000Z.db",
                                                "knowledge-20260102T000000000000Z.tar.gz"]


def test_uploads_encrypted_with_stdin_passphrase(env):
    drv = FakeDrive()
    assert offsite.run(env, drv, fake_gpg) == 0
    names = sorted(f["name"] for f in drv.files)
    assert names == ["employee-daily-20260102T000000000000Z.db.gpg", "employee-knowledge-20260102T000000000000Z.tar.gz.gpg"]
    assert all(f["appProperties"] == {offsite.MARK: "1"} for f in drv.files)
    for argv, pw in fake_gpg.seen:
        assert pw == PASS and PASS not in " ".join(argv)
        assert {"--batch", "--symmetric", "--passphrase-fd", "0", "--pinentry-mode", "loopback"} <= set(argv)
        assert argv[argv.index("--cipher-algo") + 1] == "AES256"


def test_idempotent_skip(env):
    drv = FakeDrive()
    offsite.run(env, drv, fake_gpg)
    fake_gpg.seen.clear()
    before = len(drv.files)
    assert offsite.run(env, drv, fake_gpg) == 0
    assert len(drv.files) == before and not fake_gpg.seen


def test_retention_keeps_newest_14_of_own_files_only(env):
    old = [{"id": f"o{i}", "name": f"employee-daily-202501{i:02d}T000000000000Z.db.gpg",
            "appProperties": {offsite.MARK: "1"}} for i in range(1, 20)]
    foreign = {"id": "x", "name": "employee-daily-20240101T000000000000Z.db.gpg", "appProperties": {}}
    drv = FakeDrive(old + [foreign])
    offsite.run(env, drv, fake_gpg)
    ids = {f["id"] for f in drv.files}
    daily = [f for f in drv.files if "daily" in f["name"] and f["appProperties"]]
    assert len(daily) == 14 and "x" in ids and "o1" not in ids and "o19" in ids


@pytest.mark.parametrize("pw", [None, "", "short"])
def test_refuses_missing_or_short_passphrase(env, pw):
    e = {k: v for k, v in env.items() if k != "BACKUP_PASSPHRASE"}
    if pw is not None:
        e["BACKUP_PASSPHRASE"] = pw
    drv = FakeDrive()
    assert offsite.run(e, drv, fake_gpg) == 2
    assert not drv.calls and not fake_gpg.seen


def test_folder_find_or_create(env):
    e = {k: v for k, v in env.items() if k != "BACKUP_DRIVE_FOLDER_ID"}
    drv = FakeDrive()
    offsite.run(e, drv, fake_gpg)
    folders = [f for f in drv.files if f["mimeType"] == "application/vnd.google-apps.folder"]
    assert len(folders) == 1 and folders[0]["name"] == "employee-backups"
    # found, not created again
    drv2 = FakeDrive([{"id": "F", "name": "employee-backups", "appProperties": {},
                       "mimeType": "application/vnd.google-apps.folder"}])
    offsite.run(e, drv2, fake_gpg)
    assert [f["id"] for f in drv2.files].count("F") == 1 and sum(f["mimeType"].endswith("folder") for f in drv2.files) == 1


def test_bad_folder_id_refused(env):
    assert offsite.run({**env, "BACKUP_DRIVE_FOLDER_ID": "a' or '1'='1"}, FakeDrive(), fake_gpg) == 2


def test_gpg_call_hides_passphrase(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    offsite.gpg_encrypt(["gpg", "-o", "o", "i"], PASS)
    assert seen["input"] == (PASS + "\n").encode() and PASS not in " ".join(seen["argv"])
    assert PASS not in " ".join(f"{k}={v}" for k, v in seen["env"].items())


def test_two_credential_files_refused(env):
    cd = os.path.join(os.path.dirname(env["DATABASE_PATH"]), "mcp", "google", "credentials")
    with open(os.path.join(cd, "other@x.json"), "w") as f:
        f.write("{}")
    drv = FakeDrive()
    assert offsite.run(env, drv, fake_gpg) == 2 and drv.calls == []  # G2T090-03
