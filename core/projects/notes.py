"""No-progress rule (spec 6.7). Pure; the similarity measure is the loop guard's."""
import difflib

from core.budget.loop import SIM, _norm


def same(prev: str | None, new: str) -> bool:
    n = _norm(new or "")
    if not n:
        return True
    p = _norm(prev or "")
    if not p:
        return False
    m = difflib.SequenceMatcher(None, n, p, autojunk=False)
    return m.quick_ratio() >= SIM and m.ratio() >= SIM


def next_stale(stale: int, prev: str | None, new: str) -> int:
    return stale + 1 if same(prev, new) else 1
