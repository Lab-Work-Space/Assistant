"""py-cord 2.8.1 receive fixes (core/voice/pycord_patch.py), seen live 2026-12-01."""
from types import SimpleNamespace as NS

import discord
import discord.opus
import pytest

from core.voice import pycord_patch as P
from discord.voice.packets.core import OPUS_SILENCE


class Pkt:
    def __init__(self, extended=True, ssrc=7):
        self.extended, self.ssrc = extended, ssrc

    def update_extended_header(self, data):
        return 4  # 4 bytes of RTP header extension in front of the Opus frame


class Dave:
    def __init__(self, ready=True, fail=False):
        self.ready, self.fail, self.seen = ready, fail, []

    def decrypt(self, uid, kind, data):
        self.seen.append((uid, data))
        if self.fail:
            raise ValueError("bad frame")
        return b"OPUS:" + data


def me(dave=None, proto=1, umap=None, raw=b"EXT!frame"):
    st = NS(dave_session=dave, dave_protocol_version=proto, ssrc_user_map={7: 1} if umap is None else umap)
    return NS(_decryptor_rtp=lambda p: raw, client=NS(_connection=st))


def test_extension_is_stripped_before_dave_decrypt():
    d = Dave()
    assert P.decrypt_rtp(me(d), Pkt()) == b"OPUS:frame" and d.seen == [(1, b"frame")]


def test_no_dave_returns_payload_and_unmapped_or_unready_yields_silence():
    assert P.decrypt_rtp(me(None, proto=0), Pkt()) == b"frame"
    assert P.decrypt_rtp(me(None, proto=0), Pkt(extended=False)) == b"EXT!frame"
    assert P.decrypt_rtp(me(Dave(), umap={}), Pkt()) == OPUS_SILENCE           # SSRC not mapped yet
    assert P.decrypt_rtp(me(Dave(ready=False)), Pkt()) == OPUS_SILENCE         # never feed ciphertext to Opus
    assert P.decrypt_rtp(me(Dave(fail=True)), Pkt()) == OPUS_SILENCE


def test_bad_packet_through_real_libopus_becomes_silence_not_a_dead_router():
    discord.opus._load_default()
    assert P.apply() is True and P.apply() is True                             # idempotent
    sink = NS(is_opus=lambda: False, client=NS(_connection=NS(dave_session=None)))
    dec = discord.opus.PacketDecoder(NS(sink=sink), 7)

    class Bad:
        decrypted_data, sequence, timestamp = b"\xff\xfe" * 3, 1, 960
        def __bool__(self): return True
    with pytest.raises(discord.opus.OpusError):
        discord.opus.PacketDecoder._decode_packet.__wrapped__(dec, Bad())     # what killed the router live
    out, pcm = dec._decode_packet(Bad())
    assert pcm == P.SILENCE_PCM


def test_other_pycord_version_is_not_patched(monkeypatch):
    monkeypatch.setattr(discord, "__version__", "2.9.0")
    assert P.apply() is False
