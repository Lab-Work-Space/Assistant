"""Report, result and card text of a project (spec 4.5, 9.7, 10.1). Pure: no I/O."""
import re

from core.functions.logs.masking import mask_secrets
from core.projects.lenses import LENSES
from core.projects.plan import waves

T20 = ("The attached file is what runs. The Drive document is a copy that others can edit. Changes made in it, "
       "before or after approval, have no effect. Use Ask for changes or /project revise. / "
       "ไฟล์ที่แนบกับการ์ดคือสิ่งที่จะถูกทำจริง เอกสารใน Drive เป็นสำเนาที่คนอื่นแก้ได้ "
       "การแก้เอกสารไม่ว่าก่อนหรือหลังอนุมัติไม่มีผล ให้ใช้ปุ่มขอแก้ หรือ /project revise")
# (heading en, heading th, plan key or None for host chapters)
_CH = [("What this project does, for whom, and why", "โปรเจคนี้ทำอะไร ให้ใคร และทำไม", "about"),
       ("Structure", "โครงสร้าง", "structure"),
       ("What the meeting decided, and what it did not agree on", "สิ่งที่ประชุมตัดสินใจ และเรื่องที่ยังไม่ตรงกัน", "decisions"),
       ("Tasks", "งานทั้งหมด", None), ("Order of work", "ลำดับการทำงาน", None),
       ("Budget and time", "งบประมาณและเวลา", None),
       ("Risks", "ความเสี่ยง", "risks"), ("What we do not know yet", "สิ่งที่ยังไม่รู้", "unknowns"),
       ('What "finished" means', "แบบไหนถึงเรียกว่าเสร็จ", "finished"), ("Sources", "แหล่งข้อมูล", "sources")]
_L = {  # host labels
    "en": dict(kind="Kind", what="What", done="Done when", maker="Maker", checker="Checker", needs="Needs",
               repo="Repository", use="Earlier results go into the goal", outside="Outside step", yes="yes", no="no",
               none="none", carried="finished earlier, kept", wave="Wave", same="can run at the same time",
               budget="Budget", spent="Spent so far", est="Estimate", waves="Waves", noest="No estimate yet.",
               time="about {m} min, not counting waiting for people", code="Code tasks that leave the team",
               nocode="none", version="version", result="Result report", made="What was made, and what is left",
               planned="Planned budget", actual="Actual cost",
               reviews="Reviews of the results: {low} to {high} for one pass; a rework adds another pass",
               noreviews="Reviews of the results: no estimate yet",
               accept="Reviewed", waived="Accepted without a review"),
    "th": dict(kind="ชนิด", what="รายละเอียด", done="เสร็จเมื่อ", maker="ผู้ทำ", checker="ผู้ตรวจ", needs="ต้องรอ",
               repo="Repository", use="ผลงานก่อนหน้าเข้าเป้าหมาย", outside="ขั้นตอนนอกทีม", yes="ใช่", no="ไม่",
               none="ไม่มี", carried="เสร็จแล้วจากเวอร์ชันก่อน", wave="รอบ", same="ทำพร้อมกันได้",
               budget="งบ", spent="ใช้ไปแล้ว", est="ประมาณการ", waves="จำนวนรอบ", noest="ยังไม่มีประมาณการ",
               time="ประมาณ {m} นาที ไม่รวมเวลารอคน", code="งานโค้ดที่ออกนอกทีม", nocode="ไม่มี",
               version="เวอร์ชัน", result="รายงานผล", made="สิ่งที่ทำได้ และสิ่งที่เหลือ",
               planned="งบที่วางไว้", actual="ค่าใช้จ่ายจริง",
               reviews="ค่าตรวจผลงาน: {low} ถึง {high} ต่อการตรวจหนึ่งรอบ หากต้องแก้งานจะมีรอบเพิ่ม",
               noreviews="ค่าตรวจผลงาน: ยังไม่มีประมาณการ",
               accept="ตรวจแล้ว", waived="รับงานโดยไม่ได้ตรวจ"),
}
_BODY = re.compile(r"([\\`*_\[\]#|!~])")
IN_LINE = "In line behind other projects. / รอคิวโปรเจคอื่น"
GATE = {"disabled": "Projects are off. / ปิดระบบโปรเจค", "loop_paused": "Paused by the loop guard. / หยุดโดยตัวกันวนซ้ำ",
        "ceiling": "Daily budget ceiling reached. / ถึงเพดานงบแล้ว", "pressure": "Under load, waiting. / ระบบหนาแน่น รอก่อน",
        "budget": "Project budget used up. / งบโปรเจคหมด"}
_HEAD = re.compile(r"^((?:[ \t]|[*+-](?=[ \t]))*)(#|=+[ \t]*$|-+[ \t]*$)", re.M)
_SUB = re.compile(r" {0,3}(#{1,6})[ \t]+(?=\S)")
_BREAK = re.compile(r"\r\n?|[\v\f\x1c-\x1e\x85\u2028\u2029]")  # a Markdown reader may start a line here too
_TICK = re.compile(r"^([ \t]*(?:[*+-]|\d{1,3}[.)])[ \t]+)\[([ xX])\](?=[ \t])", re.M)  # a checklist item
_FENCE = re.compile(r"[ \t]*(```|~~~)")
_CARD = re.compile(r"([\\`*_~|\[\]#><])")


def esc(s: str) -> str:
    """Plan fields: no HTML, every Markdown mark is plain text. Masked first: a backslash inside a key would hide it from the mask."""
    return _BODY.sub(r"\\\1", mask_secrets(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def esc_model(s: str, top: int = 4) -> str:
    """Model text: no HTML, no link with friendly words (the URL stays visible). Its headings start at level `top`, under those
    of the host (chapters are 2, tasks 3), so none can pass as a host chapter."""
    s = _TICK.sub(lambda m: m[1] + ("☐" if m[2] == " " else "☑"), mask_secrets(s))
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\\", "\\\\").replace("[", "\\[")
    lines, heads, rules, fence = _BREAK.sub("\n", s).split("\n"), {}, set(), None
    for i, ln in enumerate(lines):
        if f := _FENCE.match(ln):
            fence = f[1] if fence is None else None if f[1] == fence else fence
        elif fence is None and (h := _SUB.match(ln)):
            heads[i] = (len(h[1]), ln[h.end():])
        elif fence is None and ln.strip() == "---" and not (i and lines[i - 1].strip()):
            rules.add(i)  # after an empty line it is a rule, not the underline of a heading
    least = min((n for n, _ in heads.values()), default=0)
    return "\n".join(f"{'#' * min(top + heads[i][0] - least, 4)} {heads[i][1]}" if i in heads
                     else "---" if i in rules else _HEAD.sub(r"\1\\\2", ln) for i, ln in enumerate(lines))


def esc_card(s: str, cap: int) -> str:
    units = [_CARD.sub(r"\\\1", c) for c in " ".join(mask_secrets(s).split())]
    if sum(map(len, units)) <= cap:
        return "".join(units)
    out, n = [], 0
    for u in units:
        if n + len(u) > cap - 1:
            break
        out.append(u)
        n += len(u)
    return "".join(out) + "…"


def usd(micro: int) -> str:
    return f"${micro / 1e6:.4f}" if 0 < micro < 10_000 else f"${micro / 1e6:.2f}"


def review_text(rng: tuple[int, int] | None, lang: str | None = None) -> str:
    """L10/L11, the report line of `lang`; without a language L12/L13, the sentence of the approval card."""
    low, high = map(usd, rng) if rng else ("", "")
    if lang:
        return "- " + _L[lang]["reviews" if rng else "noreviews"].format(low=low, high=high)
    if not rng:
        return "Reviews: no estimate yet. / ค่าตรวจผลงาน: ยังไม่มีประมาณการ"
    return f"Reviews: {low} to {high} per pass. / ค่าตรวจผลงาน: {low} ถึง {high} ต่อรอบ"


def _review_lines(reviews: dict, L: dict, i: int) -> list[str]:
    """reviews: {task number: {lens: verdict}}; i picks the English or Thai lens name."""
    out = []
    for verdict in ("accept", "waived"):
        for num, got in sorted(reviews.items()):
            if names := [n[i] for k, n in LENSES.items() if got.get(k) == verdict]:
                out.append(f"- {L[verdict]}: T{num} ({', '.join(names)})")
    return out


def code_lines(tasks: list[dict]) -> list[str]:
    return [f"T{t['num']} -> {esc_card(t['repo'], 100)}: pushes a branch and publishes the task text in a pull request"
            for t in tasks if t.get("kind") == "code"]


def _line(s: str) -> str:
    return " ".join(esc(s).split())


def _block(s: str) -> str:
    """A plan field of several lines stays inside its own list item."""
    return esc(s).replace("\n", "\n  ")


def _task_md(t: dict, L: dict) -> str:
    o = t.get("outside")
    f = [(L["kind"], t["kind"]), (L["what"], _block(t["what"])), (L["done"], _block(t["done_when"])),
         (L["maker"], _line(t["maker"])), (L["checker"], _line(t.get("checker") or "-")),
         (L["needs"], ", ".join(f"T{n}" for n in t.get("needs") or []) or L["none"]),
         (L["repo"], _line(t.get("repo") or "-")), (L["use"], L["yes"] if t.get("use_results") else L["no"]),
         (L["outside"], f"{o['kind']}: {_block(o['what'])}" if o else L["none"])]
    return f"### T{t['num']} {_line(t['title'])}\n" + "\n".join(f"- {k}: {v}" for k, v in f)


def report_md(project, version, plan, carried, estimate, spent_micro, review_line=None) -> str:
    lang = project["lang"]
    L, tasks = _L[lang], plan["tasks"]
    ws = waves(tasks, set(carried))
    code = (version.get("plan_sha256") or "")[:12]
    head = [f"# {_line(project['topic'])}", "",
            f"P-{project['id']} {L['version']} {version['n']} · {code} · {(version.get('created_at') or '')[:10]}".rstrip(" ·"),
            "", T20, ""]
    ch4 = "\n".join(f"- T{n} ({L['carried']})" for n in sorted(carried))
    host = {
        3: "\n\n".join(x for x in [ch4, *(_task_md(t, L) for t in tasks)] if x),
        4: "\n".join(f"- {L['wave']} {i}: {', '.join(f'T{n}' for n in w)} ({L['same']})" for i, w in enumerate(ws, 1)),
        5: "\n".join([
            f"- {L['budget']}: {usd(version['budget_micro'])}", f"- {L['spent']}: {usd(spent_micro)}",
            f"- {L['waves']}: {len(ws)}",
            f"- {L['est']}: " + (L["noest"] if estimate is None else
                                 f"{usd(estimate[0])}, {L['time'].format(m=round(estimate[1] / 60))}"),
            *([review_line] if review_line else []),
            f"- {L['code']}:" + ("" if code_lines(tasks) else f" {L['nocode']}"), *(f"  - {x}" for x in code_lines(tasks))]),
    }
    out = head
    for i, (en, th, key) in enumerate(_CH):
        out += [f"## {i + 1}. {en if lang == 'en' else th}", "", esc_model(plan[key]) if key else host[i], ""]
    return "\n".join(out)


def result_md(project, tasks, spent_micro, model_text: str, reviews=None) -> str:
    L = _L[project["lang"]]
    rows = [f"- T{t['num']} {t['status']}: {_line(t['title'])}"
            + (f" {t['result_link']}" if t.get("result_link") else "") + (f" ({t['reason']})" if t.get("reason") else "")
            for t in tasks]
    if checks := _review_lines(reviews or {}, L, 0 if project["lang"] == "en" else 1):
        rows += ["", *checks]
    return "\n".join([f"# {L['result']}: {_line(project['topic'])} (P-{project['id']})", "", *rows, "",
                      f"{L['planned']}: {usd(project['budget_micro'])}", f"{L['actual']}: {usd(spent_micro)}", "",
                      f"## {L['made']}", "", esc_model(model_text), ""])


def status_text(project, tasks, spent_micro, waiting) -> str:
    """waiting: why nothing starts (a gate text or IN_LINE); None while the project moves."""
    lines = [f"P-{project['id']} {esc_card(project['topic'], 180)}", project.get("status", ""),
             f"Spent {usd(spent_micro)} of {usd(project['budget_micro'])} / ใช้ไป",
             *(f"T{t['num']} {t['status']} {esc_card(t['title'], 180)}" + (f" {t['pr_url']}" if t.get("pr_url") else "")
               + (f" (next try after {t['next_at'][11:16]} UTC)" if t["status"] == "ready" and t.get("next_at") else "")
               for t in tasks),
             *([esc_card(waiting, 180)] if waiting else [])]
    out, n = [], 0
    for ln in lines:
        if n + len(ln) + 1 > 3900:
            out.append("…")
            break
        out.append(ln)
        n += len(ln) + 1
    return "\n".join(out)
