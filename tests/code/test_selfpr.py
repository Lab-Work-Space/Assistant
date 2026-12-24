import asyncio
import datetime as dt
import json
import logging

import pytest

from core.code import selfpr as S

TOKA = "github_pat_AAAAfork0123456789abcdef"
TOKC = "github_pat_CCCCpr00123456789abcdef"
BR = "ai/ct-hq-0007-fix-thing"
SHA = "a" * 40
URL = "https://github.com/Lab-Work-Space/Assistant/pull/12"
OWN = {"login": "Labworkspace309"}


def run(c):
    return asyncio.run(c)


class Fake:
    """Scripted opener: replies is a list of (status, headers, body) consumed in order."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, method, url, headers, data, timeout):
        self.calls.append((method, url, dict(headers), data, timeout))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        st, h, b = r
        return st, h, b if isinstance(b, bytes) else json.dumps(b).encode()

    def methods(self):
        return [c[0] for c in self.calls]


def mk(*replies):
    f = Fake(*replies)
    return S.SelfPR(TOKA, TOKC, opener=f), f


def pr(**kw):
    d = {"number": 12, "html_url": URL, "user": OWN, "state": "open", "head": {"sha": SHA, "ref": BR, "repo": {"full_name": "Labworkspace309/Assistant"}}}
    d.update(kw)
    return d


def err(*replies):
    c, f = mk(*replies)
    with pytest.raises(S.SelfPrError) as e:
        run(c.read(12))
    return e.value.code


def test_constants():
    assert S.UPSTREAM == ("Lab-Work-Space", "Assistant")
    assert S.FORK_OWNER == S.BOT == "Labworkspace309"
    assert S.BASE == "master" and S.API == "https://api.github.com"


@pytest.mark.parametrize("st,h,tok", [
    (401, {}, "self_pr_auth"), (403, {"x-ratelimit-remaining": "0"}, "self_pr_rate"), (403, {"x-ratelimit-remaining": "9"}, "self_pr_forbidden"),
    (403, {}, "self_pr_forbidden"), (404, {}, "self_pr_not_found"), (422, {}, "self_pr_invalid"),
    (301, {"location": "https://evil"}, "self_pr_unavailable"), (302, {}, "self_pr_unavailable"), (500, {}, "self_pr_unavailable"),
    (503, {}, "self_pr_unavailable")])
def test_status_map(st, h, tok):
    assert err((st, h, b"{}")) == tok


def test_transport_failures():
    assert err(TimeoutError()) == "self_pr_unavailable"
    assert err((200, {}, b"x" * ((1 << 20) + 1))) == "self_pr_unavailable"
    assert err((200, {}, b"not json")) == "self_pr_unavailable"
    assert err((200, {}, b"[1]")) == "self_pr_unavailable"  # read must be an object


def test_tokens_match_error_token_shape():
    import re
    for t in ("self_pr_foreign", "self_pr_auth", "self_pr_rate", "self_pr_forbidden", "self_pr_not_found", "self_pr_invalid", "self_pr_unavailable", "self_head_moved"):
        assert re.fullmatch(r"[a-z_]{1,40}", t)


def test_request_shape_and_token_routing():
    c, f = mk((200, {}, pr()), (204, {}, b""))
    run(c.read(12))
    m, url, h, d, to = f.calls[0]
    assert (m, url) == ("GET", S.API + "/repos/Lab-Work-Space/Assistant/pulls/12") and to == 20
    assert h["Authorization"] == "Bearer " + TOKC and h["Accept"] == "application/vnd.github+json"
    assert h["X-GitHub-Api-Version"] == "2022-11-28" and h["User-Agent"] == "employee-selfpr"
    run(c.delete_branch(BR))  # token A, fork URL
    m, url, h, d, to = f.calls[1]
    assert (m, url) == ("DELETE", S.API + "/repos/Labworkspace309/Assistant/git/refs/heads/" + BR)
    assert h["Authorization"] == "Bearer " + TOKA


def test_delete_branch_rules():
    c, f = mk()
    for bad in ("master", "ai/ct-hq-0007", "ai/ct-hq-0007-a/../b", "ai/ct-hq-0007-fix\n", "../x"):
        with pytest.raises(S.SelfPrError):
            run(c.delete_branch(bad))
    assert f.calls == []


def test_delete_branch_ok_and_errors():
    c, f = mk((204, {}, b""))
    run(c.delete_branch(BR))
    c, f = mk((200, {}, b"{}"))
    with pytest.raises(S.SelfPrError) as e:
        run(c.delete_branch(BR))
    assert e.value.code == "self_pr_unavailable"
    c, f = mk((404, {}, b"{}"))
    with pytest.raises(S.SelfPrError) as e:
        run(c.delete_branch(BR))
    assert e.value.code == "self_pr_not_found"


def test_find():
    c, f = mk((200, {}, [pr()]), (200, {}, []))
    assert run(c.find(BR))["number"] == 12
    assert f.calls[0][1].endswith("/pulls?head=Labworkspace309:" + BR + "&state=open&per_page=5")
    assert run(c.find(BR)) is None


def test_create_ok_and_body():
    c, f = mk((201, {}, pr()))
    n, url = run(c.create("x" * 100, BR, "body", SHA))
    assert (n, url) == (12, URL)
    sent = json.loads(f.calls[0][3])
    assert sent == {"title": "[AI] " + "x" * 72, "head": "Labworkspace309:" + BR, "base": "master", "body": "body", "draft": False, "maintainer_can_modify": False}
    assert f.calls[0][0] == "POST"


@pytest.mark.parametrize("p", [
    pr(html_url="https://github.com/Lab-Work-Space/Assistant/pull/012"),
    pr(html_url="https://github.com/Lab-Work-Space/Assistant/pull/12/files"),
    pr(html_url="https://github.com/evil/Assistant/pull/12"),
    pr(html_url=URL + "\n")])
def test_create_bad_url(p):
    c, f = mk((201, {}, p))
    with pytest.raises(S.SelfPrError) as e:
        run(c.create("t", BR, "b", SHA))
    assert e.value.code == "self_pr_unavailable"


def test_create_head_moved():
    for p in (pr(head={"sha": "b" * 40, "repo": {"full_name": "Labworkspace309/Assistant"}}),
              pr(head={"sha": SHA, "repo": {"full_name": "evil/Assistant"}})):
        c, f = mk((201, {}, p))
        with pytest.raises(S.SelfPrError) as e:
            run(c.create("t", BR, "b", SHA))
        assert e.value.code == "self_head_moved"


def test_create_422_finds_once():
    c, f = mk((422, {}, b"{}"), (200, {}, [pr()]))
    assert run(c.create("t", BR, "b", SHA)) == (12, URL)
    assert f.methods() == ["POST", "GET"]
    c, f = mk((422, {}, b"{}"), (200, {}, []))
    with pytest.raises(S.SelfPrError) as e:
        run(c.create("t", BR, "b", SHA))
    assert e.value.code == "self_pr_invalid" and f.methods() == ["POST", "GET"]


def test_foreign_pr_refused():
    foreign = pr(user={"login": "someone"})
    # find
    c, f = mk((200, {}, [foreign]))
    with pytest.raises(S.SelfPrError) as e:
        run(c.find(BR))
    assert e.value.code == "self_pr_foreign"
    # read
    c, f = mk((200, {}, foreign))
    with pytest.raises(S.SelfPrError) as e:
        run(c.read(12))
    assert e.value.code == "self_pr_foreign"
    # create (response user foreign)
    c, f = mk((201, {}, foreign))
    with pytest.raises(S.SelfPrError) as e:
        run(c.create("t", BR, "b", SHA))
    assert e.value.code == "self_pr_foreign"
    # create 422 then find returns a foreign PR
    c, f = mk((422, {}, b"{}"), (200, {}, [foreign]))
    with pytest.raises(S.SelfPrError) as e:
        run(c.create("t", BR, "b", SHA))
    assert e.value.code == "self_pr_foreign"
    # update and close: author read first, no PATCH sent
    for op in (lambda c: c.update_body(12, "b"), lambda c: c.close(12)):
        c, f = mk((200, {}, foreign))
        with pytest.raises(S.SelfPrError) as e:
            run(op(c))
        assert e.value.code == "self_pr_foreign"
        assert "PATCH" not in f.methods()
    # login case and missing user are foreign too
    for u in ({"login": "labworkspace309"}, {}, None):
        c, f = mk((200, {}, pr(user=u)))
        with pytest.raises(S.SelfPrError):
            run(c.read(12))


def test_update_and_close_patch():
    c, f = mk((200, {}, pr()), (200, {}, pr()), (200, {}, pr()), (200, {}, pr(state="closed")))
    run(c.update_body(12, "nb"))
    assert f.methods() == ["GET", "PATCH"] and json.loads(f.calls[1][3]) == {"body": "nb"}
    assert run(c.close(12)) == "closed"
    assert json.loads(f.calls[3][3]) == {"state": "closed"}


def test_bad_number_refused():
    c, f = mk()
    for n in (0, -1, "1", True, 10 ** 10, None):
        with pytest.raises(S.SelfPrError):
            run(c.read(n))
    assert f.calls == []


def test_comments_files_compare():
    c, f = mk((200, {}, [{"body": "<!-- self-classify x", "author_association": "OWNER"}, {"body": "hi", "author_association": "OWNER"}, {"body": "spam", "author_association": "NONE"}]), (200, {}, [{"body": "r", "author_association": "MEMBER"}, {"body": "<!-- self-classify", "author_association": "OWNER"}]),
              (200, {}, [{"filename": "a"}]), (200, {}, {"status": "ahead"}))
    assert [x["body"] for x in run(c.comments(12))] == ["hi", "r"]
    assert f.calls[0][1].endswith("/issues/12/comments?per_page=100") and f.calls[1][1].endswith("/pulls/12/comments?per_page=100")
    assert run(c.files(12)) == [{"filename": "a"}]
    assert run(c.compare(SHA, "b" * 40)) == "ahead"
    assert f.calls[3][1].endswith("/compare/%s...%s" % (SHA, "b" * 40))
    with pytest.raises(S.SelfPrError):
        run(c.compare("master; x", SHA))


def test_marker_roundtrip_and_regex():
    m = S.marker("CT-HQ-0007", 3, True, SHA)
    assert m == "<!-- employee-self v1 code=CT-HQ-0007 run=3 taint=tainted head=" + SHA + " -->"
    assert S.MARKER_RE.fullmatch(m)
    assert S.marker("CT-HQ-0007", 3, False, SHA).count("taint=clean") == 1
    for bad in ("CT-H-0007", "CT-HQ-007", "x"):
        with pytest.raises(ValueError):
            S.marker(bad, 3, False, SHA)
    for bad in (0, 1000000, True):
        with pytest.raises(ValueError):
            S.marker("CT-HQ-0007", bad, False, SHA)
    with pytest.raises(ValueError):
        S.marker("CT-HQ-0007", 3, False, "A" * 40)
    assert not S.MARKER_RE.fullmatch(m + "\n")
    assert not S.MARKER_RE.fullmatch(m.replace("v1", "v2"))


def test_worker_text_cannot_forge_marker():
    t = S.neutralise("a EMPLOYEE-self b Employee-Self <!-- x --> <!--> --><!--")
    assert "employee-self" not in t.lower() and t.lower().count("employee_self") == 2
    assert "<!--" not in t and "-->" not in t
    assert "< !--" in t and "-- >" in t
    body = S.body_with_marker(t, "CT-HQ-0007", 1, False, SHA, cap=12000)
    assert body.count("employee-self") == 1 and S.MARKER_RE.fullmatch(body.rstrip().splitlines()[-1])


def test_marker_after_cap():
    body = S.body_with_marker("y" * 20000, "CT-HQ-0007", 1, False, SHA, cap=12000)
    head, _, last = body.rpartition("\n\n")
    assert len(head) == 12000 and S.MARKER_RE.fullmatch(last)


def test_token_expiry_parse():
    now = dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)
    H = "github-authentication-token-expiration"
    assert S.expiry_days({H: "2027-01-03 00:00:00 UTC"}, now) == 14
    assert S.expiry_days({H: "2026-12-19 00:00:00 UTC"}, now) == -1
    assert S.expiry_days({H: "2027-01-03 00:00:00 +0000"}, now) == 14 and S.expiry_days({H: "2027-01-03 06:00:00 +0700"}, now) == 13
    for bad in ({}, {H: "soon"}, {H: ""}):
        assert S.expiry_days(bad, now) is None
    c, f = mk((200, {H: "2026-12-30 00:00:00 UTC"}, pr()))
    run(c.read(12))
    assert c.expiring(now) == ["pr"]
    c, f = mk((200, {H: "2027-03-01 00:00:00 UTC"}, pr()))
    run(c.read(12))
    assert c.expiring(now) == []
    c, f = mk((204, {H: "2026-12-21 00:00:00 UTC"}, b""))
    run(c.delete_branch(BR))
    assert c.expiring(now) == ["fork"]


def test_trusted_app_pins_login_and_id():
    u = {"login": "emp-bot[bot]", "type": "Bot", "id": 777}
    assert S.trusted_app(u, "emp-bot", 777)
    for bad in ({**u, "id": 778}, {**u, "type": "User"}, {**u, "login": "emp-bot"}, {**u, "login": "github-actions[bot]"}, {**u, "id": "777"}, {**u, "id": True}, None, {}):
        assert not S.trusted_app(bad, "emp-bot", 777)
    for slug, i in (("", 777), ("emp-bot", 0), ("emp-bot", None), ("emp-bot", "777"), (None, 777)):
        assert not S.trusted_app(u, slug, i)  # fail closed on missing config


def test_no_token_or_body_in_logs(caplog):
    secret_body = {"message": "SECRETBODY", "user": OWN}
    caplog.set_level(logging.DEBUG)
    for reply in ((200, {}, secret_body), (401, {}, secret_body), (500, {}, b"SECRETBODY")):
        c, f = mk(reply)
        try:
            run(c.read(12))
        except S.SelfPrError:
            pass
    c, f = mk(TimeoutError(TOKC))
    with pytest.raises(S.SelfPrError):
        run(c.read(12))
    text = caplog.text
    assert caplog.records and TOKA not in text and TOKC not in text and "SECRETBODY" not in text and "Bearer" not in text
