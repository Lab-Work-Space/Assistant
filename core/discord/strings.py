"""Fixed user-facing strings for the Discord layer (spec 3.3, 5.5). No free text from users or models."""
PLACEHOLDER = "..."
TRUNCATED = "[output truncated]"
BUTTON_INACTIVE = "This button is no longer active. / ปุ่มนี้ใช้งานไม่ได้แล้ว"
NOT_ALLOWED = "This bot is not available in this channel. / บอทไม่ได้เปิดใช้ในช่องนี้"
INTERNAL_ERROR = "Something went wrong. / เกิดข้อผิดพลาด"
VOICE_NOT_AVAILABLE = "voice_not_available"
APPROVED = "Approved. / อนุมัติแล้ว"
REJECTED = "Rejected. / ปฏิเสธแล้ว"
NOT_APPROVER = "not_approver: only the approver role can decide. / เฉพาะผู้อนุมัติเท่านั้น"
EXPIRED = "expired: this request has expired. / คำขอหมดอายุแล้ว"
ALREADY_DECIDED = "already_decided / ตัดสินแล้ว"

# -- voice (spec 12.12.14): every code is an ephemeral reply "<code>: english / ไทย". Fixed text only.
_V = {
    "voice_disabled": ("voice is disabled", "ระบบเสียงถูกปิดอยู่"),
    "live_capture_disabled": ("live transcription is off", "การถอดเสียงสดปิดอยู่"),
    "paid_tier_not_confirmed": ("the owner has not confirmed the paid Gemini tier, so nothing is recorded", "เจ้าของยังไม่ยืนยันแพ็กเกจ Gemini แบบเสียเงิน จึงไม่บันทึก"),
    "opus_not_loaded": ("the voice library (libopus) is missing", "ไม่พบไลบรารีเสียง (libopus)"),
    "not_in_voice": ("join a voice channel first", "ต้องอยู่ในช่องเสียงก่อน"),
    "target_not_allowed": ("this voice channel is not enabled for the bot", "ช่องเสียงนี้ไม่ได้เปิดใช้กับบอท"),
    "voice_busy": ("a voice session is already active", "มีเซสชันเสียงที่ทำงานอยู่แล้ว"),
    "consent_gap": ("recording stays off until the owner confirms consent", "ยังไม่บันทึกจนกว่าเจ้าของจะยืนยันความยินยอม"),
    "notice_failed": ("could not post the recording notice, so nothing is recorded", "โพสต์ประกาศการบันทึกไม่สำเร็จ จึงไม่บันทึก"),
    "not_allowed": ("only someone in that voice channel or an approver can do this", "ทำได้เฉพาะผู้อยู่ในช่องเสียงนั้นหรือผู้อนุมัติ"),
    "no_session": ("no active voice session", "ไม่มีเซสชันเสียงที่ทำงานอยู่"),
    "receive_failed": ("live transcription unavailable", "ถอดเสียงสดไม่พร้อมใช้งาน"),
    "ok_join_talk": ("joined; after the notice I listen for persona names", "เข้าช่องเสียงแล้ว หลังประกาศแล้วจะฟังชื่อ persona"),
    "ok_join": ("joined the voice channel (speech replies only, no recording)", "เข้าช่องเสียงแล้ว (พูดตอบอย่างเดียว ไม่บันทึก)"),
    "ok_leave": ("left the voice channel", "ออกจากช่องเสียงแล้ว"),
    "ok_record_start": ("notice posted; recording starts after the delay", "โพสต์ประกาศแล้ว จะเริ่มบันทึกหลังหน่วงเวลา"),
    "ok_record_stop": ("stopping, the note will be posted", "กำลังหยุดและสรุปบันทึก"),
    "ok_optout": ("you are opted out of voice recording", "ยกเลิกการบันทึกเสียงของคุณแล้ว"),
    "music_off": ("music is disabled", "ระบบเพลงถูกปิดอยู่"),
    "nothing_playing": ("nothing is playing", "ไม่มีเพลงที่เล่นอยู่"),
    "ok_music_skip": ("skipped", "ข้ามแล้ว"),
    "ok_music_stop": ("stopped and the queue is cleared", "หยุดและล้างคิวแล้ว"),
    "invalid_query": ("the song name must be 1-200 plain characters, not start with '-' and hold no secrets", "ชื่อเพลงต้องยาว 1-200 ตัวอักษรธรรมดา ห้ามขึ้นต้นด้วย '-' และห้ามมีความลับ"),
    "invalid_source": ("give one source only", "ระบุแหล่งเพลงได้แหล่งเดียว"),
    "bad_url": ("that link is not allowed", "ลิงก์นี้ใช้ไม่ได้"),
    "queue_full": ("the music queue is full", "คิวเพลงเต็มแล้ว"),
    "recording_active": ("music cannot play while recording", "เล่นเพลงไม่ได้ระหว่างบันทึกเสียง"),
    "music_unavailable": ("music is not available right now", "ระบบเพลงยังไม่พร้อมใช้งาน"),
    "music_source_failed:extractor": ("could not find or load that song on YouTube", "หาหรือโหลดเพลงนี้จาก YouTube ไม่ได้"),
    "music_source_failed:unavailable": ("that video is unavailable", "วิดีโอนี้ใช้งานไม่ได้"),
    "music_source_failed:too_long": ("that video is too long (max 15 min)", "วิดีโอยาวเกินไป (สูงสุด 15 นาที)"),
    "music_source_failed:too_large": ("that video is too large", "วิดีโอใหญ่เกินไป"),
    "music_source_failed:live": ("live streams are not supported", "ไม่รองรับไลฟ์สด"),
    "music_source_failed:playlist": ("playlists are not supported", "ไม่รองรับเพลย์ลิสต์"),
    "music_source_failed:geo": ("that video is blocked in this region", "วิดีโอนี้ถูกบล็อกในภูมิภาคนี้"),
    "ok_optin": ("you are opted in to voice recording", "อนุญาตการบันทึกเสียงของคุณแล้ว"),
}
# -- department huddles (TASK-068): ephemeral "<english> / <ไทย>"; the code is never user text
_H = {
    "not_dept_channel": ("run this in a department chat channel (not a thread) that is mapped to a department", "ใช้ในห้องแชตของแผนกที่ตั้งค่าไว้ (ไม่ใช่เธรด) เท่านั้น"),
    "not_in_huddle": ("run this inside a huddle thread", "ใช้ในเธรดของ huddle เท่านั้น"),
    "invalid_participants": ("not enough valid participants: add extra:<persona id> from another department", "ผู้เข้าร่วมไม่พอหรือไม่ถูกต้อง: เพิ่ม extra:<persona id> จากแผนกอื่น"),
    "too_many_participants": ("too many participants; at most {n} extra fit", "ผู้เข้าร่วมมากเกินไป เพิ่มได้อีกไม่เกิน {n} คน"),
    "huddle_open": ("a huddle is already open in this channel: {link}", "มี huddle เปิดอยู่แล้วในห้องนี้: {link}"),
    "missing_permission": ("{persona} lacks the Discord permission {perm} in this channel", "{persona} ไม่มีสิทธิ์ Discord {perm} ในห้องนี้"),
    "discord_error": ("could not create the thread", "สร้างเธรดไม่สำเร็จ"),
    "not_open": ("this huddle is already ending or closed", "huddle นี้กำลังปิดหรือปิดแล้ว"),
    "ok_start": ("huddle started: {link}", "เริ่ม huddle แล้ว: {link}"),
    "ok_end": ("ending the huddle", "กำลังปิด huddle"),
}


def huddle_reply(code: str, **kw) -> str:
    e, t = _H.get(code, _H["discord_error"])
    return f"{e} / {t}".format(**{"n": 0, "link": "", **kw})


LIVE_UNAVAILABLE = "live transcription unavailable / ถอดเสียงสดไม่พร้อมใช้งาน"
NO_SPEECH = "done: no speech captured. / เสร็จแล้ว: ไม่มีเสียงพูดที่บันทึกได้"


def voice_reply(code: str) -> str:
    en, th = _V.get(code, ("something went wrong", "เกิดข้อผิดพลาด"))
    return f"{code}: {en} / {th}"


def _google(provider: str) -> tuple[str, str, str, str]:
    """(service EN, service TH, Google retention EN, TH): shared by the notes and the talk notices."""
    if provider == "google-stt":
        return ("Google Cloud Speech-to-Text and is handled under Google Cloud terms",
                "Google Cloud Speech-to-Text และอยู่ภายใต้เงื่อนไขของ Google Cloud",
                "Google may keep it for a limited time under those terms.",
                "Google อาจเก็บไว้ชั่วคราวตามเงื่อนไขดังกล่าว")
    return ("Google (Gemini API, paid tier)", "Google (Gemini API แบบเสียเงิน)",
            "Under Google's paid API terms it is not used to train Google's models; "
            "Google may keep it for a limited time only to detect abuse.",
            "ตามเงื่อนไข API แบบเสียเงินของ Google จะไม่ถูกใช้ฝึกโมเดลของ Google "
            "แต่ Google อาจเก็บไว้ชั่วคราวเพื่อตรวจจับการใช้งานที่ไม่เหมาะสมเท่านั้น")


def voice_notice_text(provider: str, retention_days: int = 90) -> str:
    """S1212-05/13, 12.12.23: our copy vs Google's retention. provider: gemini | google-stt."""
    svc_en, svc_th, g_en, g_th = _google(provider)
    return (f"This voice channel is being transcribed. We keep audio only in memory and delete our copy right after each "
            f"~30-second piece is transcribed. The audio is sent to {svc_en} for transcription and processed outside Thailand "
            f"at a location Google chooses. {g_en} "
            f"The meeting note is visible only to the members who spoke and approvers, and kept {retention_days} days. "
            f"Use Opt out or /voice optout to be excluded; an approver can erase a note.\n"
            f"ช่องเสียงนี้กำลังถอดเสียง เราเก็บเสียงในหน่วยความจำเท่านั้น และลบสำเนาของเราทันทีหลังถอดเสียงแต่ละช่วง ~30 วินาที "
            f"เสียงจะถูกส่งไปยัง {svc_th} เพื่อถอดเสียง และประมวลผลนอกประเทศไทยในตำแหน่งที่ Google เลือก "
            f"{g_th} "
            f"บันทึกการประชุมเห็นได้เฉพาะผู้ที่พูดและผู้อนุมัติ เก็บ {retention_days} วัน "
            f"กด Opt out หรือ /voice optout เพื่อไม่ถูกบันทึก ผู้อนุมัติลบบันทึกได้")


# TASK-070 G1T070-04/05, OQ-4: what you say until you pause (up to 30 s) is the posted unit; the 8 s name-only follow-up
# and the kept posts are disclosed. The owner approves this wording.
TALK_LINE = ("Voice talk: what you say until you pause (up to 30 s) is read; if it starts with a persona's name (e.g. \"Praw ...\") "
             "it and the persona's reply go to the bot's server conversation log (kept until deleted) and the history, like a typed message. "
             "If you say only a name and pause, your next utterance within 8 s counts too. Anything else is discarded right after "
             "transcription. Lines already written stay if you opt out.\n"
             "โหมดคุยด้วยเสียง: สิ่งที่คุณพูดจนกว่าจะหยุดพัก (ไม่เกิน 30 วินาที) จะถูกอ่าน หากขึ้นต้นด้วยชื่อ persona (เช่น \"พราว ...\") "
             "คำพูดและคำตอบของ persona เขียนลงไฟล์บันทึกสนทนาของบอทบนเซิร์ฟเวอร์ (เก็บจนกว่าลบ) และในประวัติเหมือนข้อความที่พิมพ์ "
             "ถ้าพูดแค่ชื่อแล้วหยุด สิ่งที่คุณพูดครั้งถัดไปภายใน 8 วินาทีจะถูกนับด้วย ส่วนอื่นทั้งหมดจะถูกทิ้งทันทีหลังถอดเสียง "
             "บรรทัดที่เขียนไปแล้วจะยังอยู่แม้คุณ opt out")


# TASK-072 G1T072-06 (owner sign-off 2026-12-01): the talk notice says Praw may join by herself. Kept short: the late-joiner
# copy of the notice (with its link) must stay within Discord's 2000 characters.
FOLLOW_EN = "Praw may join on her own to follow a Founder."
FOLLOW_TH = "พราวอาจเข้ามาเองเพื่อติดตาม Founder"


def voice_talk_notice_text(provider: str) -> str:
    """Talk-only notice: the same Google, paid-tier and outside-Thailand disclosure, no notes or retention sentence."""
    svc_en, svc_th, g_en, g_th = _google(provider)
    return (f"This voice channel is in voice talk mode. We keep audio only in memory and delete our copy right after each "
            f"piece (up to 30 s, cut at your pauses) is transcribed. The audio is sent to {svc_en} for transcription and "
            f"processed outside Thailand at a location Google chooses. {g_en} "
            f"Use Opt out or /voice optout to be excluded. {FOLLOW_EN}\n"
            f"ช่องเสียงนี้อยู่ในโหมดคุยด้วยเสียง เราเก็บเสียงในหน่วยความจำเท่านั้น และลบสำเนาของเราทันทีหลังถอดเสียงแต่ละช่วง "
            f"(ไม่เกิน 30 วินาที ตัดที่จังหวะที่คุณหยุดพัก) เสียงจะถูกส่งไปยัง {svc_th} เพื่อถอดเสียง "
            f"และประมวลผลนอกประเทศไทยในตำแหน่งที่ Google เลือก {g_th} "
            f"กด Opt out หรือ /voice optout เพื่อไม่ถูกถอดเสียง {FOLLOW_TH}\n" + TALK_LINE)


REASK_TEXT = ("Earlier opt-out choices may have been lost in a restore. If you want to opt out, please do so again now. "
              "Recording stays off until the owner confirms consent.\n"
              "ตัวเลือก opt-out ก่อนหน้าอาจหายไปจากการกู้คืนข้อมูล หากต้องการไม่ถูกบันทึก กรุณากด opt-out อีกครั้ง "
              "จะไม่บันทึกจนกว่าเจ้าของยืนยันความยินยอม")
