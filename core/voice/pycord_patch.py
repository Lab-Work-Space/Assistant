"""Receive-side fixes for py-cord 2.8.1 (pinned in pyproject.toml). Applied only to that exact version.

Seen live 2026-12-01: capture died on the first voice packets (OpusError in the packet router).
1. `PacketDecryptor.decrypt_rtp` removes the DAVE layer before stripping the RTP header extension, but DAVE
   encrypts only the Opus frame; it also never sets the payload when DAVE is off or the speaker's SSRC is not
   mapped yet. The fix strips the extension first, then DAVE-decrypts the Opus frame or yields silence.
2. One undecodable packet raises OpusError in `PacketDecoder._decode_packet`, which ends the router thread and
   disables capture. The fix turns that packet into 20 ms of silence.
"""
import logging

import discord

_log = logging.getLogger(__name__)
STATS: dict[str, int] = {}  # receive counters (counts only), logged by the session as voice.rx_stats
FIRST_FAIL: dict[str, str] = {}  # first DAVE decrypt failure: error class/message and group state (no audio)
SILENCE_PCM = bytes(3840)  # 20 ms of 48 kHz stereo s16le
VERSION = "2.8.1"


def _n(key: str) -> None:
    STATS[key] = STATS.get(key, 0) + 1


def _transport(self, packet) -> bytes:
    """Transport (AEAD) decryption, then strip the RTP header extension by its declared length.
    py-cord's rtpsize decryptor already cuts a fixed 8 bytes (`result[8:]`), so stripping again emptied the frame
    (seen live: 0-byte payloads); for that mode decrypt here and cut exactly once."""
    if self.mode == "aead_xchacha20_poly1305_rtpsize":
        packet.adjust_rtpsize()
        raw = self.box.decrypt(packet.decrypted_data or packet.data, bytes(packet.header), packet.nonce + b"\x00" * 20)
    else:
        raw = self._decryptor_rtp(packet)
    return raw[packet.update_extended_header(raw):] if packet.extended else raw


def decrypt_rtp(self, packet):
    from discord.voice.packets.core import OPUS_SILENCE
    payload = _transport(self, packet)
    state = self.client._connection
    dave = state.dave_session
    if dave is None or not getattr(state, "dave_protocol_version", 0):
        _n("rx_plain")
        return payload
    uid = state.ssrc_user_map.get(packet.ssrc)
    if not dave.ready or uid is None:
        _n("rx_unready" if not dave.ready else "rx_unmapped")
        return OPUS_SILENCE  # E2EE frame we cannot open yet: never hand ciphertext to the Opus decoder
    try:
        import davey
        out = dave.decrypt(uid, davey.MediaType.audio, payload)
        _n("rx_dave_ok")
        return out
    except Exception as e:
        if "UnencryptedWhenPassthroughDisabled" in str(e):
            # the sender's frame carries no DAVE marker: it is plain Opus (transport-encrypted only). Use it; a frame
            # that is not valid Opus still becomes silence in _decode_packet.
            _n("rx_dave_plain")
            if "plain_tail" not in FIRST_FAIL:
                FIRST_FAIL.update(plain_tail=payload[-2:].hex(), plain_len=str(len(payload)))  # marker check only
            return payload
        _n("rx_dave_fail")
        if not FIRST_FAIL:
            try:
                ids = [str(x) for x in dave.get_user_ids()]
                FIRST_FAIL.update(error=type(e).__name__, detail=str(e)[:160], in_group=str(str(uid) in ids),
                                  group_size=str(len(ids)), passthrough=str(dave.can_passthrough(uid)),
                                  epoch=str(getattr(dave, "epoch", None)), extended=str(bool(packet.extended)))
            except Exception as e2:
                FIRST_FAIL.update(error=type(e).__name__, probe_error=type(e2).__name__)
        return OPUS_SILENCE


def _safe_decode(orig):
    def _decode_packet(self, packet):
        try:
            return orig(self, packet)
        except discord.opus.OpusError:
            _n("rx_opus_error")
            return packet, SILENCE_PCM
    _decode_packet.__wrapped__ = orig
    return _decode_packet


INTAKE_ID = None  # callable -> the intake client's user id; None (or an unknown id) = recording refused


def _guard(orig):
    """G1T072-01: only the intake client's voice connection may record; persona (talker) connections never do."""
    def start_recording(self, *a, **k):
        want = INTAKE_ID() if INTAKE_ID is not None else None
        if want is None or getattr(getattr(getattr(self, "client", None), "user", None), "id", None) != want:
            raise RuntimeError("recording_not_allowed")
        return orig(self, *a, **k)
    start_recording.__wrapped__ = orig
    return start_recording


def apply() -> bool:
    """Idempotent. The recording guard is installed on any py-cord version; the receive fixes only on 2.8.1."""
    from discord.voice.client import VoiceClient
    if not hasattr(VoiceClient.start_recording, "__wrapped__"):
        VoiceClient.start_recording = VoiceClient.start_listening = _guard(VoiceClient.start_recording)
    if discord.__version__ != VERSION:
        _log.warning("pycord_patch skipped: py-cord %s, patch is for %s", discord.__version__, VERSION)
        return False
    from discord.voice.receive.reader import PacketDecryptor
    PacketDecryptor.decrypt_rtp = decrypt_rtp
    dec = discord.opus.PacketDecoder
    if not hasattr(dec._decode_packet, "__wrapped__"):
        dec._decode_packet = _safe_decode(dec._decode_packet)
    return True
