"""Plan validation (spec 4.4), waves and hash (4.6). Pure: no I/O."""
import hashlib
import re
from dataclasses import dataclass

from core.mcp.policy import ID_KINDS, canonical
from core.tools_builtin.service import clean_text

_HIDDEN = dict.fromkeys(
    [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0, *range(0x180B, 0x1810),
     *range(0x200B, 0x200E), 0x2065, *range(0xFE00, 0xFE10), *range(0xFFF0, 0xFFF9), *range(0xE0000, 0xE1000)])  # unassigned ones too (G2T094-04)
# chapter fields: (min, max) length after cleaning
_CHAPTERS = {"about": (20, 6000), "structure": (1, 8000), "decisions": (1, 8000), "risks": (1, 6000),
             "unknowns": (1, 6000), "finished": (5, 3000), "sources": (1, 4000)}
_HINT = {
    "too_many_tasks": "A plan has at most 20 tasks, carried ones included.",
    "bad_number": "num must be a whole number from 1 to 20, used once.",
    "number_taken": "This number belongs to a finished task; use a free number.",
    "text_length": "Text length is outside the allowed range.",
    "no_done_when": "done_when must say how to tell the task is finished.",
    "unknown_persona": "maker and checker must be enabled persona ids.",
    "checker_is_maker": "The checker must be a different persona than the maker.",
    "checker_needed": "The owner persona makes this task, so name another persona as checker.",
    "unknown_need": "needs lists a number that is not a task of this plan or a finished task.",
    "cycle": "The needs of these tasks form a cycle.",
    "repo_needed": "A code task needs repo: one valid repository name.",
    "repo_not_allowed": "This repository is not allowed here, or repo is set on a work task.",
    "code_outside": "A code task cannot have an outside step.",
    "goal_too_long": "Title, what and done_when together are too long for a code goal.",
    "member_no_call": "A member made by HR cannot make a task with an outside step of kind call; give it to the department head",
}


@dataclass(frozen=True)
class PlanError:
    token: str
    num: int | None
    hint: str


def hidden(s: str) -> str:
    return s.translate(_HIDDEN)


def squeeze(s: str) -> str:
    """G2T094-06: blank space cannot push the rest of a text out of the reader's view."""
    return re.sub(r"[^\S\n]{9,}", " " * 8, re.sub(r"\n\s*\n\s*\n", "\n\n", s))


def _clean(v):
    if isinstance(v, str):
        return squeeze(clean_text(hidden(v))).strip()
    if isinstance(v, list):
        return [_clean(x) for x in v]
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    return v


def _repo_key(r: str) -> str:
    return r.casefold().removesuffix(".git")


def check(raw: dict, *, personas: set[str], owner: str, carried: set[int],
          own_repos: set[str], members: frozenset = frozenset()) -> tuple[dict | None, list[PlanError]]:
    plan, errs = _clean(raw), []
    own = {_repo_key(r) for r in own_repos}

    def bad(tok, num=None, field=""):
        errs.append(PlanError(tok, num, _HINT[tok] + (f" ({field})" if field else "")))

    for f, (lo, hi) in _CHAPTERS.items():
        if not lo <= len(plan.get(f) or "") <= hi:
            bad("text_length", None, f"{f}: {lo} to {hi} characters")
    tasks = plan.get("tasks") or []
    if len(tasks) + len(carried) > 20:
        bad("too_many_tasks")
    seen, out = set(), []
    for t in tasks:
        n = t.get("num")
        if not (type(n) is int and 1 <= n <= 20) or n in seen:
            bad("bad_number", n)
        elif n in carried:
            bad("number_taken", n)
        seen.add(n)
        for f, lo, hi in (("title", 3, 120), ("what", 10, 4000), ("done_when", 5, 1000)):
            ln = len(t.get(f) or "")
            if f == "done_when" and not ln:
                bad("no_done_when", n)
            elif not lo <= ln <= hi:
                bad("text_length", n, f"{f}: {lo} to {hi} characters")
        o = t.get("outside")
        if o and not 5 <= len(o.get("what") or "") <= 300:
            bad("text_length", n, "outside what: 5 to 300 characters")
        t = {**t, "needs": sorted(set(t.get("needs") or []))}
        maker, checker, repo = t.get("maker"), t.get("checker"), t.get("repo")
        if t.get("kind") == "code":
            t["maker"] = "praw"
            t.pop("checker", None)
            t["use_results"] = bool(t.get("use_results")) and bool(t["needs"])
            if o:
                bad("code_outside", n)
            if not ID_KINDS["gh_repo"](repo):
                bad("repo_needed", n)
            elif _repo_key(repo) in own:
                bad("repo_not_allowed", n)
            goal = f"{t.get('title')}\n\n{t.get('what')}\n\nDone when: {t.get('done_when')}"
            if len(goal) > (3400 if t["use_results"] else 4000):
                bad("goal_too_long", n)
        else:
            t["use_results"] = False
            if repo is not None:
                bad("repo_not_allowed", n)
            if maker not in personas or (checker and checker not in personas):
                bad("unknown_persona", n)
            elif checker and checker == maker:
                bad("checker_is_maker", n)
            elif not checker and maker == owner:
                bad("checker_needed", n)
            elif not checker:
                t["checker"] = owner
            if maker in members and o and o.get("kind") == "call":
                bad("member_no_call", n)
        out.append(t)
    known = {t["num"] for t in out if type(t.get("num")) is int} | carried
    for t in out:
        if any(x not in known for x in t["needs"]):
            bad("unknown_need", t.get("num"))
    left = {t["num"] for t in out if type(t.get("num")) is int} - {n for w in waves(
        [{**t, "needs": [x for x in t["needs"] if x in known]} for t in out if type(t.get("num")) is int],
        carried) for n in w}
    if left:
        bad("cycle", min(left))
    if errs:
        return None, errs[:10]
    return {**plan, "tasks": out}, []


def waves(tasks: list[dict], done: set[int]) -> list[list[int]]:
    left = {t["num"]: set(t.get("needs") or []) - done for t in tasks if t["num"] not in done}
    out = []
    while left:
        w = sorted(n for n, d in left.items() if not d)
        if not w:  # a cycle or a need that never finishes: nothing more can run
            break
        out.append(w)
        for n in w:
            del left[n]
        for d in left.values():
            d.difference_update(w)
    return out


def plan_sha(project_id: int, n: int, budget_micro: int, plan: dict) -> str:
    c = canonical({"project": project_id, "n": n, "budget_micro": budget_micro, "plan": plan})
    return hashlib.sha256(c.encode("utf-8", "surrogatepass")).hexdigest()
