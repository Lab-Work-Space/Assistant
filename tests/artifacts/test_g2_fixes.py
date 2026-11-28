"""TASK-050 Gate 2 fixes: G2-03/05 card text, G2-07 CVSS severity, G2-02 shared reuse set."""
import pytest

from core.artifacts import checks
from core.artifacts.service import GRANT_PH, ArtifactService, clean
from core.discord.embeds import approval_embed
from core.jobs.kinds.artifact_build import _osv_token, _sev, cvss3_score
from tests.artifacts.envhelp import MAIN, TOOL_TOML, build_ready, make_env
from tests.artifacts.test_task050_acceptance import HOSTED, apr


@pytest.mark.parametrize("vec,score", [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H", 10.0),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N", 6.5),
    ("CVSS:3.0/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H", 7.8),
    ("CVSS:2.0/AV:N/AC:L/Au:N/C:C/I:C/A:C", 0.0), ("garbage", 0.0), ("CVSS:3.1/AV:N", 0.0)])
def test_cvss3_score(vec, score):
    assert cvss3_score(vec) == score


def test_sev_reads_vector_only_when_ghsa_absent_and_mal_still_blocks():
    v = {"severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]}
    assert _sev(v) == "CRITICAL"
    assert _sev({"database_specific": {"severity": "low"}, **v}) == "LOW"
    assert _sev({"severity": [{"score": "CVSS:3.1/AV:L/AC:H/PR:H/UI:R/S:U/C:L/I:N/A:N"}]}) == ""
    assert _osv_token([("PyPI", "x", "1")], [[{"id": "PYSEC-1", "sev": _sev(v), "fixed": True}]]) == "deps_vulnerable:x"
    assert _osv_token([("PyPI", "x", "1")], [[{"id": "MAL-1", "sev": "", "fixed": False}]]) == "deps_vulnerable:x"


def test_reuse_set_covers_per_persona_tokens():
    s = checks.reuse_set({"DISCORD_BOT_TOKEN_PRAW": "p", "MCP_X": "m", "ANTHROPIC_API_KEY": "a", "OTHER": "o"})
    assert {"p", "m", "a"} <= s and "o" not in s


async def test_card_shows_tool_descriptions_once_escaped_and_narrow_refreshes_summary(tmp_path, db):
    e = await make_env(tmp_path, db)
    await build_ready(e, files={"main.py": MAIN, "manifest.toml": HOSTED})
    row = await apr(e)
    art = row["payload"]["artifact"]
    assert GRANT_PH in art["card"]["tpl"] and GRANT_PH not in await e.ctx.db.fetchval("SELECT summary FROM approvals WHERE code=?1", row["code"])
    before = await e.ctx.db.fetchval("SELECT summary FROM approvals WHERE code=?1", row["code"])
    assert "granted write" in before and "a.example.com" in before
    assert await e.svc.narrow(row["code"], None, {"remove_host": "a.example.com"}, "cli:admin") == "ok"
    assert await e.svc.narrow(row["code"], None, {"tool": "demo", "class": "blocked"}, "cli:admin") == "ok"
    after = await e.ctx.db.fetchval("SELECT summary FROM approvals WHERE code=?1", row["code"])
    assert "a.example.com" not in after and "b.example.com" in after and "granted blocked" in after and "granted write" not in after


def test_descs_cap_budget_and_single_line():
    d = {"parts": {"s": {"type": "mcp", "tools": {f"t{i}": "read" for i in range(20)}}}}
    res = {"tool_desc": {"s": {f"t{i}": "x" * 300 + "\n@everyone" for i in range(20)}}, "part_manifests": {"s": {}}, "manifest": {}}
    out = ArtifactService._descs(d, res)["s"]
    assert all(len(v) <= 150 and "\n" not in v for v in out.values())
    assert any(v == "(full text in the review file)" for v in out.values())
    assert clean("@everyone\x07") == "@​everyone "


def test_markdown_escaped_once_on_card():
    a = {"id": "1", "code": "C", "kind": "artifact_enable", "title": "t", "summary": "Tool a_b: x (y)", "access": ["class:art_x=read"],
         "requested_by": "p"}
    assert approval_embed(a).description == "Tool a\\_b: x (y)"
