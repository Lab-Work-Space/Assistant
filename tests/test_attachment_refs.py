"""TASK-061-05: attachment refs (spec 3.3, 5.7) captured by refs() and passed to AgentRequest at all 3 call sites."""
import dataclasses
import types
from pathlib import Path

from core.discord.attachments import previews, refs
from core.interfaces import AgentRequest, AppContext, AttachmentRef, ToolContext

CDN = "https://cdn.discordapp.com/attachments/1/2/"


def att(name="f.pdf", url=None, size=10, ct="application/pdf"):
    return types.SimpleNamespace(filename=name, url=url or CDN + name, size=size, content_type=ct)


def msg(own=(), replied=None, resolved=True):
    ref = None
    if replied is not None:
        res = types.SimpleNamespace(attachments=list(replied)) if resolved else types.SimpleNamespace()
        ref = types.SimpleNamespace(resolved=res)
    return types.SimpleNamespace(attachments=list(own), reference=ref)


def test_interface_shapes():
    f = {x.name: x for x in dataclasses.fields(AttachmentRef)}
    assert list(f) == ["id", "filename", "content_type", "size", "url"] and AttachmentRef.__dataclass_params__.frozen
    assert AgentRequest.__dataclass_fields__["attachments"].default == ()
    tc = ToolContext.__dataclass_fields__
    assert tc["attachments"].default == () and tc["tainted"].default is False and tc["urls"].default_factory is set
    assert AppContext.__dataclass_fields__["tools_builtin"].default is None


def test_order_ids_and_truncation():
    out = refs(msg([att("a.txt", ct=None), att("x" * 300, ct="c" * 300)], [att("r.png", url="https://media.discordapp.net/r.png")]))
    assert [a.id for a in out] == ["a1", "a2", "a3"] and [a.filename[:5] for a in out] == ["a.txt", "xxxxx", "r.png"]
    assert out[0].content_type == "" and len(out[1].filename) == 120 and len(out[1].content_type) == 100


def test_drops_non_cdn_and_non_https():
    out = refs(msg([att(url="http://cdn.discordapp.com/a"), att(url="https://evil.example/a"),
                    att(url="https://cdn.discordapp.com.evil.example/a"), att("ok.txt")]))
    assert [a.filename for a in out] == ["ok.txt"] and out[0].id == "a1"


def test_cap_20_and_unresolved_reply():
    assert len(refs(msg([att(f"{i}.txt") for i in range(15)], [att(f"r{i}.txt") for i in range(15)]))) == 20
    assert refs(msg([att()], [att("r.txt")], resolved=False))[0].id == "a1" and len(refs(msg([att()], [att("r")], resolved=False))) == 1
    assert refs(types.SimpleNamespace(attachments=[], reference=None)) == ()


async def test_client_handler_passes_attachments(tmp_path):
    from core.discord import client as C
    from tests.test_discord_layer import G, HUMAN, persona, world
    w = world(tmp_path)
    runs = []

    class Eng:
        async def run(self, req): runs.append(req)
    w.ctx.engine = Eng()
    w.ctx.personas = types.SimpleNamespace(get=lambda i: persona(i, i), all=lambda: [])
    w.ctx.sinks = types.SimpleNamespace(for_channel=lambda ch, p: None)
    w.app.persona_by_user_id[901] = "tek"
    m = types.SimpleNamespace(channel=w.ch["allowed"], guild=types.SimpleNamespace(id=G), webhook_id=None,
                              reference=types.SimpleNamespace(resolved=types.SimpleNamespace(attachments=[att("r.txt")])),
                              attachments=[att("a.txt")], author=types.SimpleNamespace(id=HUMAN, bot=False, display_name="h"),
                              content="x", mentions=[types.SimpleNamespace(id=901)])
    await C.default_message_handler(w.app, m)
    assert [a.filename for a in runs[0].attachments] == ["a.txt", "r.txt"]


def test_all_three_call_sites_pass_attachments():
    root = Path(__file__).resolve().parents[1] / "core"
    for f in ("gate/reply_gate.py", "discord/client.py", "discord/threads.py"):
        assert "refs(" in (root / f).read_text(), f



# ---- Discord link previews
def emb(title="", desc="", site=""):
    return types.SimpleNamespace(title=title, description=desc, provider=types.SimpleNamespace(name=site))


async def _nosleep(s):
    _nosleep.waited = s


async def test_previews_from_message_reply_and_late_edit():
    m = types.SimpleNamespace(content="see https://x.example", embeds=[emb("LabWorkspace หน้าเว็บบริษัท", "Design\ncanvas\u200b", "Claude Design")],
                              reference=types.SimpleNamespace(resolved=types.SimpleNamespace(embeds=[emb("Old", "", "")])))
    assert await previews(m, _nosleep) == ("Claude Design | LabWorkspace หน้าเว็บบริษัท | Design canvas", "Old")
    _nosleep.waited = None
    late = types.SimpleNamespace(embeds=[emb("Later", "d")])

    async def fetch(i):
        assert i == 7
        return late
    m = types.SimpleNamespace(id=7, content="https://x.example", embeds=[], reference=None, channel=types.SimpleNamespace(fetch_message=fetch))
    assert await previews(m, _nosleep) == ("Later | d",) and _nosleep.waited == 1.5


async def test_previews_no_link_no_wait_and_fetch_failure_is_quiet():
    _nosleep.waited = None
    assert await previews(types.SimpleNamespace(content="hi", embeds=[], reference=None), _nosleep) == () and _nosleep.waited is None

    async def boom(i):
        raise RuntimeError("403")
    m = types.SimpleNamespace(id=1, content="http://x", embeds=[], reference=None, channel=types.SimpleNamespace(fetch_message=boom))
    assert await previews(m, _nosleep) == ()
    many = types.SimpleNamespace(content="", embeds=[emb(str(i)) for i in range(9)], reference=None)
    assert len(await previews(many, _nosleep)) == 3


def _img(proxy=None, url="https://origin.example/o.png"):
    return types.SimpleNamespace(proxy_url=proxy, url=url)


def emb_img(title="", site="", image=None, thumb=None):
    return types.SimpleNamespace(title=title, description="", provider=types.SimpleNamespace(name=site), image=image, thumbnail=thumb)


async def test_preview_image_refs_from_proxy_url_only(monkeypatch):
    monkeypatch.setattr(__import__('core.discord.attachments', fromlist=['x']), 'PREVIEW_IMAGES', True)
    ok = "https://images-ext-1.discordapp.net/external/abc/https/x.example/i.png"
    m = types.SimpleNamespace(content="", reference=None, embeds=[
        emb_img("Vid", "YouTube", image=_img(ok)),                       # row gets [image p1]
        emb_img("", "X", thumb=_img("https://media.discordapp.net/t.png")),  # image-only row, site first
        emb_img("Origin", "", image=_img(None)),                          # origin url is never used
        emb_img("Evil", "", image=_img("https://media.discordapp.net.evil.example/p.png")),
    ])
    img: list = []
    rows = await previews(m, _nosleep, images=img)
    assert rows == ("YouTube | Vid | [image p1]", "X | [image p2]", "Origin")
    assert [(r.id, r.url, r.size, r.filename) for r in img] == [("p1", ok, 0, ""), ("p2", "https://media.discordapp.net/t.png", 0, "")]


async def test_preview_image_host_and_scheme_refused_and_images_none_unchanged():
    bad = ["http://media.discordapp.net/a.png", "https://media.discordapp.net:8443/a.png", "https://u@media.discordapp.net/a.png",
           "https://cdn.discordapp.com/a.png", "https://evil.example/a.png"]
    m = types.SimpleNamespace(content="", reference=None, embeds=[emb_img(f"t{i}", image=_img(u)) for i, u in enumerate(bad)])
    img: list = []
    assert await previews(m, _nosleep, images=img) == ("t0", "t1", "t2") and img == []
    ok = types.SimpleNamespace(content="", reference=None, embeds=[emb_img("t", image=_img("https://media.discordapp.net/a.png"))])
    assert await previews(ok, _nosleep) == ("t",)  # images=None: text rows only, no tag


def test_call_sites_and_engine_carry_preview_refs():
    root = Path(__file__).resolve().parents[1] / "core"
    for f in ("gate/reply_gate.py", "discord/client.py", "discord/threads.py"):
        t = (root / f).read_text()
        assert "images=" in t and "preview_refs=tuple(img)" in t, f
    assert "previews=req.preview_refs" in (root / "agents/engine.py").read_text()
    from core.interfaces import AgentRequest, ToolContext
    assert AgentRequest.__dataclass_fields__["preview_refs"].default == () and ToolContext.__dataclass_fields__["previews"].default == ()



async def test_preview_images_off_until_hosts_confirmed():
    from core.discord import attachments as A
    assert A.PREVIEW_IMAGES is False  # G2T063-04: owner has not accepted the assumed hosts
    img = []
    e = types.SimpleNamespace(title="t", description="", provider=None,
                              image=types.SimpleNamespace(proxy_url="https://media.discordapp.net/x.png", url="https://o/x.png"), thumbnail=None)
    m = types.SimpleNamespace(content="", embeds=[e], reference=None)
    assert await previews(m, _nosleep, images=img) == ("t",) and img == []
