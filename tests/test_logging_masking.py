import json
import logging
import os
import stat

import pytest

from core.functions.logs import logsystem, masking
from core.functions.logs.masking import mask_secrets as M

TOKEN = "MTIzNDU2Nzg5MDEyMzQ1Njc4" + ".abcdef." + "abcdefghijklmnopqrstuvwxyz0"  # shape only, fake
SHAPES = [
    TOKEN, "sk-ant-api03-abcdefghij", "AIza" + "a" * 35, "discord.com/api/webhooks/123/abc_DEF-1",
    "postgresql://u:secretpw@h/db", "Bearer abc.def", "Authorization: Basic xyz\nx-api-key: k1", "ya29.a0Afoo-bar",
    "https://x/webhooks/123/" + "a" * 64, "plain words", "",
]


def mklog(tmp_path):
    return logsystem.Log(str(tmp_path / "app.jsonl"))


def lines(tmp_path, capsys):
    capsys.readouterr()
    return [json.loads(x) for x in (tmp_path / "app.jsonl").read_text().splitlines()]


def test_shapes_masked_and_idempotent():
    for s in SHAPES:
        assert M(M(s)) == M(s)
    for s in SHAPES[:9]:
        assert M(s) != s
    assert M("postgresql://u:secretpw@h/db") == "postgresql://u:***@h/db"
    assert "secretpw" not in M(SHAPES[6]) and "k1" not in M(SHAPES[6])
    assert M("hello world input_tokens") == "hello world input_tokens"


def test_exact_forms_and_short_ignored():
    masking.set_exact(["abc", "", None, "p@ss word/1234"])
    assert M("abc stays") == "abc stays"  # short ignored
    for form in ("p@ss word/1234", "p%40ss%20word%2F1234"):
        assert M(f"x {form} y") == "x *** y"
    masking.set_exact(['pa"ss\\word123'])
    assert M(json_dump('pa"ss\\word123')) == "***"


def json_dump(s):
    return json.dumps(s)[1:-1]


def test_write_log_masks_nested_keys_and_fields(tmp_path, capsys):
    masking.set_exact(["supersecretvalue-1"])
    lg = mklog(tmp_path)
    lg.write_log("svc", "evt", "WARNING", a="supersecretvalue-1", b={"access_token": [1, 2], "input_tokens": 5,
                 "n": [{"api-key": None, "ok": "x"}]}, c=7)
    rec = lines(tmp_path, capsys)[0]
    assert rec["system"] == "svc" and rec["level"] == "WARNING" and rec["event"] == "evt"
    assert rec["fields"] == {"a": "***", "b": {"access_token": "***", "input_tokens": 5,
                             "n": [{"api-key": "***", "ok": "x"}]}, "c": 7}


def test_no_masking_failure_when_unset_or_short(tmp_path, capsys):
    masking.set_exact(["", "ab"])
    lg = mklog(tmp_path)
    lg.write_log("s", "e", note="ab cd")
    r = lines(tmp_path, capsys)[0]
    assert r["event"] == "e" and r["fields"] == {"note": "ab cd"}


def test_masking_failure_fails_closed(tmp_path, capsys):
    masking.set_exact(["supersecretvalue-1"])
    lg = mklog(tmp_path)
    # a secret hidden in a KEY survives field masking, whole-line check catches it
    lg.write_log("s", "e", **{"supersecretvalue-1": 1})
    r = lines(tmp_path, capsys)[0]
    assert r == {"event": "log.masking_failure", "system": "s"}


def test_library_records_masked_and_levels(tmp_path, capsys):
    masking.set_exact(["supersecretvalue-1"])
    lg = mklog(tmp_path)
    h = logsystem.install_logging(lg, "INFO")
    try:
        logging.getLogger("somelib").warning("tok %s %s", "supersecretvalue-1", {"password": "x"})
        logging.getLogger("somelib").warning("d %(a)s", {"a": {"token": "q"}})
        r = lines(tmp_path, capsys)
        assert "supersecretvalue-1" not in json.dumps(r) and "***" in r[0]["fields"]["msg"]
        assert "'q'" not in r[1]["fields"]["msg"]
        for n in logsystem.LIBRARY_LOGGERS:
            assert logging.getLogger(n).getEffectiveLevel() >= logging.WARNING
    finally:
        logging.getLogger().removeHandler(h)


def test_file_modes_and_dir_checks(tmp_path):
    d = tmp_path / "logs"
    logsystem.prepare_log_dir(str(d))
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    lg = logsystem.Log(str(d / "app.jsonl"))
    assert stat.S_IMODE(os.stat(d / "app.jsonl").st_mode) == 0o600
    lg.close()
    (tmp_path / "ln").symlink_to(d)
    with pytest.raises(logsystem.LogDirError):
        logsystem.prepare_log_dir(str(tmp_path / "ln"))
    os.chmod(d, 0o755)
    with pytest.raises(logsystem.LogDirError):
        logsystem.prepare_log_dir(str(d))
    (tmp_path / "evil").symlink_to(tmp_path / "x")
    with pytest.raises(OSError):
        logsystem.Log(str(tmp_path / "evil"))  # O_NOFOLLOW (dangling symlink)
    os.link(d / "app.jsonl", tmp_path / "hard")
    with pytest.raises(logsystem.LogDirError):
        logsystem.Log(str(d / "app.jsonl"))  # nlink 2


def test_backslash_tail_probe():
    assert "TAIL" not in M("Authorization: abc\\TAIL")
    assert "TAIL" not in M("Bearer abc\\TAIL")
    assert "TAIL" not in M("postgresql://u:abc\\TAIL@h/d")


def test_voice_debug_passes_only_dave_handshake_lines():
    import logging
    from core.functions.logs.logsystem import _DaveOnly
    f = _DaveOnly()

    def rec(level, msg):
        return logging.LogRecord("discord.voice.gateway", level, "", 0, msg, (), None)
    for unsafe in ("Voice websocket frame received: %s", "Sending voice websocket frame: %s.", "Unhandled op code: %s with data %s",
                   "Sending MLS key package with data: %s", "Received IP discovery packet with data %s"):
        assert not f.filter(rec(logging.DEBUG, unsafe)), unsafe   # whole frames: voice token, secret key
    assert not f.filter(rec(logging.INFO, "Identifying ourselves: %s"))
    assert f.filter(rec(logging.DEBUG, "Processed MLS welcome for transition %s")) and f.filter(rec(logging.WARNING, "x"))


def test_google_genai_info_noise_is_pinned_to_warning(tmp_path):
    import logging
    from core.functions.logs import logsystem
    logsystem.install_logging(logsystem.Log(str(tmp_path / "a.jsonl"), stdout=False), "INFO")
    assert logging.getLogger("google_genai.models").getEffectiveLevel() == logging.WARNING


@pytest.mark.parametrize("secret", [
    "O" + "A" * 23 + "." + "abcdef" + "." + "a" * 27,  # RT-B-08: Discord token starting with O
    "sk-proj-" + "a1B2" * 8, "sk-" + "a1B2c3D4" * 3,
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.sig_abc-123",
    "AKIA" + "ABCDEFGH12345678",
])
def test_redteam_b08_shapes_masked(secret):
    assert M(f"pasted {secret} end") == "pasted *** end"


def test_redteam_b08_url_basic_auth_and_benign():
    assert M("https://bob:hunter22@example.com/x") == "https://bob:***@example.com/x"
    assert M("see https://example.com/a:b and task-list-item-with-dashes sk-short") == "see https://example.com/a:b and task-list-item-with-dashes sk-short"
    assert M("x" * 200000 + "://") == "x" * 200000 + "://"


def test_gate2_task090_jwt_linear_and_empty_user_url():
    import time
    t = time.process_time()
    assert M("eyJ-" * 50_000) == "eyJ-" * 50_000  # G2T090-01: was 21 s CPU at 200 KB (quadratic)
    assert time.process_time() - t < 2
    assert M("redis://:hunter2hunter2@cache:6379/0") == "redis://:***@cache:6379/0"  # G2T090-02


@pytest.mark.parametrize("pre", ["\\n", "\\t"])
def test_gate2_task090_escaped_newline_left_context(pre):  # G2T090-04: JSON-escaped tool results
    for sec in ("sk-proj-" + "a1B2" * 8, "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.sig", "AKIAABCDEFGH12345678"):
        out = M('"x":"' + pre + sec + '"')
        assert sec not in out and "***" in out


def test_g2t090_06_pii_in_log_fields_only(tmp_path):
    import json
    from core.functions.logs.logsystem import Log
    from core.functions.logs.masking import mask_log
    tid = "1101700230708"  # valid check digit
    assert mask_log(f"to a.b+c@mail.example.co.th id {tid} / 1-1017-00230-70-8") == "to <email> id <id> / <id>"
    thai = tid.translate(str.maketrans("0123456789", "๐๑๒๓๔๕๖๗๘๙"))
    assert mask_log(f"1 1017 00230 70 8|{thai}|0101593499255") == "<id>|<id>|<id>"  # G2T091-05: as printed on the card, Thai digits, 0-series
    keep = "ts 1766480787123 snowflake 111111111111111111 wrong 1101700230709 a@b x@"
    assert mask_log(keep) == keep
    assert M(f"a@b.com {tid}") == f"a@b.com {tid}"  # tool results and Discord text keep them
    p = tmp_path / "l.jsonl"
    log = Log(str(p), stdout=False)
    log.write_log("t", "x", "INFO", who=["a@b.com"], n={"id": tid}, num=int(tid))
    log.close()
    f = json.loads(p.read_text())["fields"]
    assert f == {"who": ["<email>"], "n": {"id": "<id>"}, "num": int(tid)}


@pytest.mark.parametrize("unit", ["a", "a@", "a.", "a@b", "a@b.", "1", "1-", "a-", "\\n", "@b.c"])
def test_g2t090_06_linear_on_200kb(unit):
    import time
    from core.functions.logs.masking import mask_log
    t = time.process_time()
    mask_log(unit * (200_000 // len(unit)))
    assert time.process_time() - t < 2


def test_header_mask_is_linear_on_blank_lines_and_still_masks():
    import time
    from core.functions.logs.masking import mask_secrets
    assert mask_secrets("\n\n  Authorization: abc\n\tx-api-key = def") == "\n\n  Authorization: ***\n\tx-api-key = ***"
    t0 = time.monotonic()
    mask_secrets("\n" * 65536)  # took 51 s
    assert time.monotonic() - t0 < 5
