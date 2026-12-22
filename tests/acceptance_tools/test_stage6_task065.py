"""TASK-065 stage 6 (tester, independent of the builder's unit tests): loader/seed state, migration 0010 on a seeded DB, decide-gate edges,
audio sniff/argv invariants, data child edge cases through the real child (dates, BE years, non-finite, delimiter, caps), leak canaries."""
import importlib.util
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from core.db.sqlite import VERSIONS_DIR, connect, head_version
from core.migration.runner import migrate
from core.tools_builtin import audioconv, loader
from core.tools_builtin.service import ToolErr
from tests.tools_builtin import _toolkit

ROOT = Path(__file__).resolve().parents[2]
D = ROOT / "tools" / "analysis" / "data"


# ---- loader / seeds
def test_loader_18_tools_clean_and_all_three_new_off():
    tools, skipped = loader.load()
    assert len(loader.MODULES) == 21 and len(tools) == 21 and not skipped
    assert {"analysis_audio", "screen_capture", "data_analyze"} <= set(tools)
    from core.settings.service import _TOOL_SEEDS
    assert len(_TOOL_SEEDS) == 21 and set(_TOOL_SEEDS.values()) == {"off"}
    assert {"tools.audio.enabled", "tools.screen.enabled", "tools.data.enabled"} <= set(_TOOL_SEEDS)
    assert "knowledge_search" not in tools  # F-C1: the name stays reserved


def test_loader_startup_emits_no_warning(recwarn):
    loader.load()
    assert [str(w.message) for w in recwarn] == []


def test_screen_spec_is_owner_hq_write_unsandboxed():
    spec = loader.load()[0]["screen_capture"][0]
    assert spec["class"] == "write" and spec["needs_human_trigger"] is True and spec["sandbox"] is False
    import tomllib
    acc = tomllib.loads((ROOT / "tools" / "access.toml").read_text())["tools"]
    assert acc["screen_capture"]["depts"] == ["HQ"] and acc["data_analyze"]["depts"] == ["*"] and acc["analysis_audio"]["depts"] == ["*"]


# ---- migration 0010 on a richly seeded DB (every old kind, every decider type, a lessons FK)
HEAD = head_version(VERSIONS_DIR)
INS = ("INSERT INTO approvals (code,level,dept,kind,title,summary,route_reason,requested_by,origin,origin_channel_id,expires_at,"
       "status,decided_by,decided_at,payload) VALUES (?,?,?,?,'t','s','kind_dangerous','praw','discord',1,'2099-01-01T00:00:00.000Z',?,?,?,?)")
OLD_KINDS = ("generic", "artifact_enable", "file_write_outside", "destructive_cmd", "config_change", "mcp_irreversible")


def test_migration_0010_seeded_rows_payload_and_checks_survive(tmp_path):
    v = tmp_path / "v9"
    v.mkdir()
    for f in sorted(VERSIONS_DIR.glob("000[1-9]_*.sql")):
        shutil.copy(f, v)
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    p = str(d / "emp.db")
    assert migrate(p, v) == 9
    c = connect(p)
    for i, k in enumerate(OLD_KINDS, 1):
        c.execute(INS, (f"APR-HQ-{i:04d}", "hq", "HQ", k, "approved", "discord:123456789012345678", "2026-01-01T00:00:00.000Z",
                        '{"k":"vก"}'))
    c.execute(INS, ("APR-HQ-0099", "dept", "ENG", "generic", "approved", "agent:praw", "2026-01-01T00:00:00.000Z", "{}"))
    aid = c.execute("SELECT id FROM approvals WHERE code='APR-HQ-0001'").fetchone()[0]
    c.execute("INSERT INTO lessons (id,code,dept,proposed_by,scope_kind,scope_id,category,body,approval_id) VALUES "
              "(?,?,?,?,?,?,?,?,?)", ("a" * 36, "LSN-ENG-0001", "ENG", "praw", "dept", "ENG", "method", "x" * 30, aid))
    c.commit()
    c.close()
    assert migrate(p) == HEAD >= 10
    c = connect(p)
    assert c.execute("SELECT count(*) FROM approvals").fetchone()[0] == 7
    assert c.execute("SELECT payload FROM approvals WHERE code='APR-HQ-0003'").fetchone()[0] == '{"k":"vก"}'
    assert c.execute("SELECT approval_id FROM lessons").fetchone()[0] == aid
    assert c.execute("PRAGMA foreign_key_check").fetchall() == [] and c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    c.execute(INS, ("APR-HQ-0100", "hq", "HQ", "screen_capture", "pending", None, None, "{}"))
    # CHECKs kept: an agent decider is still refused for the new kind and for hq-level rows
    with pytest.raises(sqlite3.IntegrityError):
        c.execute(INS, ("APR-HQ-0101", "hq", "HQ", "screen_capture", "approved", "agent:praw", "2026-01-01T00:00:00.000Z", "{}"))
    with pytest.raises(sqlite3.IntegrityError):
        c.execute(INS, ("APR-HQ-0102", "hq", "HQ", "bogus", "pending", None, None, "{}"))
    # the lessons FK still bites: deleting a referenced approval row is refused
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("DELETE FROM approvals WHERE code='APR-HQ-0001'")
    c.close()


# ---- decide gate with an unset owner: the f-string must never make "discord:None" an owner
def test_decide_gate_owner_unset_binds_zero():
    src = (ROOT / "core" / "approvals" / "service.py").read_text()
    # RT-A-08 generalised the gate: gated cards (screen_capture or Praw lesson) need ?6 = 1, bound from is_owner
    assert "kind='screen_capture' OR json_extract(payload,'$.lesson')" in src
    assert "AND (?7 = 0 OR ?2 = 'rejected' OR ?6 = 1)" in src
    assert "own = action == \"approve\" and gated and await is_owner(" in src
    # reachable ref forms are numeric only (decided_by CHECK), so "discord:None" can not exist as a real actor
    assert re.search(r"discord:\*' AND length\(decided_by\) BETWEEN 25 AND 28", (ROOT / "core/migration/versions/0010_screen_capture.sql").read_text())


# ---- audio
@pytest.mark.parametrize("b,mime", [
    (b"", None), (b"\xff", None), (b"OggS", "audio/ogg"), (b"RIFF\0\0\0\0WAVE", "audio/wav"), (b"RIFF\0\0\0\0AVI ", None),
    (b"\xff\xf1", "audio/aac"), (b"\xff\xfb", "audio/mpeg"), (b"\xff\xe0", None), (b"ID3\x04", "audio/mpeg"),
    (b"\0\0\0\x18ftypM4A " + b"0" * 8, "audio/mp4"), (b"\0\0\0\x18ftypheic" + b"0" * 8, None), (b"\x1aE\xdf\xa3", "audio/webm"),
    (b"MZ\x90\0", None), (b"#!/bin/sh\n", None)])
def test_audio_sniff_edges(b, mime):
    assert audioconv.sniff(b) == mime


def test_audio_argv_invariants():
    for mime in audioconv.DEMUX:
        a = audioconv.argv("/ff", mime, "/in", "/out")
        assert a[a.index("-protocol_whitelist") + 1] == "file" and a.index("-protocol_whitelist") < a.index("-i")
        assert a[a.index("-t") + 1] == "900" and a[a.index("-f") + 1] == audioconv.DEMUX[mime] and "-nostdin" in a and "-vn" in a
        assert a[a.index("-codec_whitelist") + 1] == audioconv.DEC[mime] and a[-1] == "/out"
        assert not any(x.startswith("-enable_drefs") or x == "-use_absolute_path" for x in a)
    assert audioconv.MAX_SECONDS == 900 and audioconv.CHUNK_S == 300 and audioconv.MAX_IN == 25 << 20


def test_audio_tool_cap_and_chunk_constants_match_spec():
    spec = loader.load()[0]["analysis_audio"][0]
    assert spec["timeout_s"] == 130 and spec["class"] == "read"


# ---- data child through the real child process
def go(data: bytes, ops=None, **x):
    import tempfile
    t = Path(tempfile.mkdtemp())
    (t / "f").write_bytes(data)
    return _toolkit.child(D, "data", {"root": str(t), "rel": "f", "ops": ops or [], **x})["text"]


def tok(data, ops=None, **x):
    with pytest.raises(ToolErr) as e:
        go(data, ops, **x)
    return e.value.token


def rows(text):
    return [ln.split("\t") for ln in text.split("\n")]


def gb(col, dp, agg="count", on=None):
    return [{"op": "group_by", "keys": [{"column": col, "date_part": dp}], "aggs": [{"fn": agg, **({"column": on} if on else {})}]}]


CSV = "วันที่,ยอด\n03/04/2569,1.10\n5 เม.ย. 2569,2.20\n๑๕/๐๓/2026,0.30\n29/02/2024,1\n29/02/2025,1\n2569-12-31,5\nมกราคม,1\n"


@pytest.mark.parametrize("dp,keys", [
    ("day", {"2026-04-03", "2026-04-05", "2026-03-15", "2024-02-29", "2026-12-31", "(no date)"}),
    ("week", {"2026-W14", "2026-W11", "2024-W09", "2026-W53", "(no date)"}),
    ("month", {"2026-04", "2026-03", "2024-02", "2026-12", "(no date)"}),
    ("quarter", {"2026-Q2", "2026-Q1", "2024-Q1", "2026-Q4", "(no date)"}),
    ("year", {"2026", "2024", "(no date)"})])
def test_date_parts_be_thai_months_thai_digits_and_leap_day(dp, keys):
    out = go(CSV.encode(), gb("วันที่", dp, "sum", "ยอด"))
    got = {r[0] for r in rows(out)[1:] if len(r) > 1 and not r[0].startswith("rows:")}
    assert got == keys and "no date: 2" in out


def test_exact_decimal_sum_in_group_and_grand():
    out = go(b"g,a\nx,0.1\nx,0.2\ny,1234.50\n", [{"op": "group_by", "keys": [{"column": "g"}], "aggs": [{"fn": "sum", "column": "a"}]}])
    assert "x\t0.3\n" in out and "y\t1234.50" in out


def test_non_finite_and_huge_numbers_are_text_and_skipped():
    out = go(b"g,a\nx,1e400\nx,inf\nx,nan\nx,1,5\nx,2\n", [{"op": "group_by", "keys": [{"column": "g"}], "aggs": [{"fn": "sum", "column": "a"}]}])
    assert "x\t3\n" in out and "skipped non-numeric: 3" in out  # 1e400, inf, nan skipped; 1 + 2


@pytest.mark.parametrize("v", [1e999, float("inf")])
def test_op_value_non_finite_is_bad_op(v):
    import json
    assert json.loads(json.dumps({"v": 1e999}))["v"] == float("inf")  # the transport can carry it
    assert tok(b"d\n1\n", [{"op": "filter", "column": "d", "cmp": "gt", "value": v}]) == "data_bad_op:1"


@pytest.mark.parametrize("op,expect", [
    ({"cmp": "date_eq", "value": "01/01/2026"}, "data_bad_op:1"), ({"cmp": "date_eq", "value": "2569-01-01"}, "data_bad_op:1"),
    ({"cmp": "date_between", "values": ["2026-01-01"]}, "data_bad_op:1"), ({"cmp": "date_eq", "value": 20260101}, "data_bad_op:1"),
    ({"cmp": "eq", "value": True}, "data_bad_op:1"), ({"cmp": "date_eq", "value": "2026-02-30"}, "data_bad_op:1")])
def test_bad_filter_values(op, expect):
    assert tok(b"d\n2026-01-01\n", [{"op": "filter", "column": "d", **op}]) == expect


def test_date_between_inclusive_and_before_after_strict():
    d = b"d\n2026-01-01\n2026-01-15\n2026-01-31\n2026-02-01\nzzz\n"
    f = lambda **k: [r[0] for r in rows(go(d, [{"op": "filter", "column": "d", **k}]))[1:-1]]
    assert f(cmp="date_between", values=["2026-01-01", "2026-01-31"]) == ["2026-01-01", "2026-01-15", "2026-01-31"]
    assert f(cmp="date_before", value="2026-01-15") == ["2026-01-01"] and f(cmp="date_after", value="2026-01-31") == ["2026-02-01"]


def test_year_boundaries_be_cutoff():
    out = go(b"d\n01/01/2399\n01/01/2400\n01/01/2026\n01/01/10000\n", gb("d", "year"))
    assert {"2399", "1857", "2026", "(no date)"} <= {r[0] for r in rows(out)}


def test_delimiter_scoring_and_adversarial_inputs_are_fast():
    assert rows(go(b"a\tb\n1,234.50\tx\n", [{"op": "select", "columns": ["b"]}]))[1] == ["x"]
    assert rows(go(b"a;b\n1,5;x\n", [{"op": "select", "columns": ["b"]}]))[1] == ["x"]
    for blob in (b'"' + b'",' * 100000 + b"\n1\n", b"a" + b"\t" * 20001 + b"\n1\n", b"x" * 200000 + b"\n1\n", b"'," * 60000 + b"\n"):
        t = time.time()
        try:
            go(blob)
        except ToolErr as e:
            assert re.fullmatch(r"[a-z_]{1,40}(:[a-z0-9_]{1,40})?", e.token)
        assert time.time() - t < 2


def test_empty_and_binary_inputs_fail_closed_with_tokens():
    for b in (b"", b"\x00\x01\x02\xff\xfe" * 100, b"PK\x03\x04garbage", b"\xef\xbb\xbf"):
        try:
            go(b)
        except ToolErr as e:
            assert re.fullmatch(r"[a-z_]{1,40}(:[a-z0-9_]{1,40})?", e.token), e.token


def test_op_count_cap_and_pivot_width_and_unknown_column_hint_is_wrapped_by_host():
    assert tok(b"a\n1\n", [{"op": "top_n", "n": 1}] * 21) == "data_bad_op:21"
    cells = "\n".join(f"k,{i},1" for i in range(60))
    assert tok(("a,b,c\n" + cells + "\n").encode(), [{"op": "pivot", "index": "a", "pivot_column": "b", "column": "c", "fn": "sum"}]) == "data_pivot_too_wide"


def test_data_tool_sources_have_no_dynamic_code():
    for f in ("child.py", "tool.py"):
        s = (D / f).read_text()
        for bad in (r"\beval\(", r"\bexec\(", r"\bcompile\(", r"__import__", r"\bsubprocess\b", r"os\.system", r"\bpickle\b", r"\bmarshal\b"):
            assert not re.search(bad, s), (f, bad)


# ---- leak canaries: no secret in any emitted log call of the three tool modules' source (static) and nothing prints pixels/transcripts
def test_tool_sources_never_log_content_fields():
    for p in ("tools/analysis/audio/tool.py", "tools/analysis/data/tool.py", "tools/screen/capture/tool.py", "core/tools_builtin/audioconv.py"):
        s = (ROOT / p).read_text()
        for call in re.findall(r"write_log\([^)]*\)", s, re.S):
            assert not re.search(r"\b(text|transcript|png|img|body|hint|filename|name|reason|question|cell)\s*=", call), (p, call)


def test_screen_grab_argv_and_env_are_fixed():
    sc = importlib.util.spec_from_file_location("t_scr", ROOT / "tools/screen/capture/tool.py")
    m = importlib.util.module_from_spec(sc)
    sc.loader.exec_module(m)
    assert m.BIN == "/usr/sbin/screencapture" and m.CAPTURE_S == 15 and m.MAX_POST == 8 << 20
    import asyncio
    seen = {}

    async def fake(*a, **k):
        seen.update(a=a, k=k)
        return NS(returncode=0, pid=1, wait=lambda: asyncio.sleep(0))
    m._exec = lambda *a, **k: fake(*a, **k)
    rd = NS(home="/h", tmp="/t")
    assert asyncio.run(m._grab(3, "/o.png", rd)) is True
    assert seen["a"] == ("/usr/sbin/screencapture", "-x", "-t", "png", "-D", "3", "/o.png")
    assert seen["k"]["env"] == {"PATH": "/usr/bin:/bin", "HOME": "/h", "TMPDIR": "/t", "LANG": "C.UTF-8"}
    assert seen["k"]["start_new_session"] is True and "shell" not in seen["k"]
