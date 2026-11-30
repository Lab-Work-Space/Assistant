"""web_search (TASK-063, spec 2026-11-30-phase3c-roundA-spec.md §9/§19 + Gate 1 G063-01..03, G063-09): Google Search grounding.
Titles and links only (snippets dropped, G063-02). Queries, URLs and redirect URIs are never logged."""
import asyncio
import collections
import logging
import time
import unicodedata
from urllib.parse import quote_plus, urlsplit

from core.agents.untrusted import wrap_untrusted
from core.budget import prices
from core.functions.logs.masking import mask_secrets
from core.interfaces import ProviderError, ToolResult
from core.provider.registry import parse_model
from core.tools_builtin import net
from core.tools_builtin.service import ToolErr

log = logging.getLogger(__name__)

SPEC = {
    "name": "web_search",
    "description": "Search the web with Google Search. Returns titles and links as untrusted data; links can then be read with analysis_link.",
    "parameters": {"type": "object", "additionalProperties": False, "required": ['query'], "properties": {'query': {'type': 'string', 'minLength': 2, 'maxLength': 200}, 'max_results': {'type': 'integer', 'minimum': 1, 'maximum': 8}}},
    "class": "read",
    "timeout_s": 40,
    "setting": "tools.search.enabled",
}

CALL_S, RESOLVE_S = 20.0, 12.0  # 20 + 12 < timeout_s 40 (G063-03)
GOOGLE_HOST, REDIRECT_PATH = "vertexaisearch.cloud.google.com", "/grounding-api-redirect/"
PER_RUN, PER_HOUR, PER_DAY = 5, 30, 200
_RUNS: collections.OrderedDict = collections.OrderedDict()
_HOUR: dict = {}
_DAY: collections.deque = collections.deque()


def _cap(agent: str, run_id: str) -> None:
    """shortcut: process-local counters (lost on restart), upgrade to a DB table if a restart loop matters."""
    now = time.monotonic()
    while _DAY and now - _DAY[0] > 86400:
        _DAY.popleft()
    h = _HOUR.setdefault(agent, collections.deque())
    while h and now - h[0] > 3600:
        h.popleft()
    if _RUNS.get(run_id, 0) >= PER_RUN:
        raise ToolErr("search_limit:run")
    if len(h) >= PER_HOUR:
        raise ToolErr("search_limit:hour")
    if len(_DAY) >= PER_DAY:
        raise ToolErr("search_limit:day")
    _RUNS[run_id] = _RUNS.pop(run_id, 0) + 1
    while len(_RUNS) > 256:
        _RUNS.popitem(last=False)
    h.append(now)
    _DAY.append(now)


def one_line(s, n: int) -> str:
    """Strip C0/C1, bidi/format and line breaks to one line, mask, cap (G063-02)."""
    s = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else "" if unicodedata.category(c) == "Cf" else c
                for c in str(s or ""))
    return mask_secrets(" ".join(s.split()))[:n]


async def resolve(rd, uri: str, i: int) -> str | None:
    """One redirect hop to the origin URL, or None (G063-01). The Location is never fetched."""
    try:
        norm, host, _, scheme = net.check_url(uri)
        if scheme != "https" or host != GOOGLE_HOST or not urlsplit(norm).path.startswith(REDIRECT_PATH):
            return None
        r = await net.fetch(norm, rd.root, max_bytes=0, max_redirects=0, allow_hosts=(GOOGLE_HOST,), urls=None,
                            out_name=f"r{i}", extra={"any_status": 1, "headers": 1})
        loc = [v for k, v in r.get("headers") or [] if str(k).lower() == "location"]
        if not r.get("ok") or r.get("status") not in (301, 302, 303, 307, 308) or len(loc) != 1:
            return None
        if len(loc[0]) >= 512 or "***" in loc[0]:  # net._clean truncates at 512 and masks
            return None
        return net.check_url(loc[0])[0]
    except (ValueError, TypeError, KeyError):
        return None


async def run(args: dict, env) -> ToolResult:
    app, tctx, svc = env.app, env.tctx, env.svc
    t0 = time.monotonic()
    q = " ".join(str(args.get("query", "")).split())
    if len(q) < 2 or mask_secrets(q) != q:  # outbound model-written string: exfil channel
        raise ToolErr("query_refused")
    _cap(tctx.agent.id, tctx.run_id)
    if await app.budget.level(tctx.agent.id) not in ("ok", "warn"):
        raise ToolErr("budget_exhausted")
    try:
        prov, mid = parse_model(app.config.default_cheap_model)
    except ProviderError:
        prov, mid = "", ""
    ad = app.providers.get("google") if prov == "google" else None
    fam = prices.search_family(mid)
    # 12.12.23: free tier trains on inputs; no Anthropic fallback exists for search
    if ad is None or not hasattr(ad, "web_search") or not app.config.gemini_paid_tier_confirmed or fam is None:
        raise ToolErr("search_unavailable")
    try:
        results, usage, queries = await ad.web_search(model=mid, query=q, timeout_s=CALL_S)
    except ProviderError as e:  # no response: nothing billed
        log.info("tools.search query_len=%d results_n=0 searches=0 ms=%d error=%s", len(q), (time.monotonic() - t0) * 1000, e.code)
        raise ToolErr("search_failed:rate_limited" if e.code == "rate_limited" else "search_failed") from None
    # Gemini 3 bills per query (at least 1 when chunks exist), 2.5 and older per grounded prompt
    n = (len(queries) or int(bool(results))) if fam == "query" else int(bool(results or queries))
    await app.budget.record(tctx.agent.id, "google", mid, usage, "search", units=n, ref=tctx.run_id)  # before resolution
    results = results[:args.get("max_results", 5)]
    origin = []
    with svc.rundir() as rd:
        try:
            origin = await asyncio.wait_for(asyncio.gather(*(resolve(rd, r["uri"], i) for i, r in enumerate(results))), RESOLVE_S)
        except asyncio.TimeoutError:
            origin = []
    lines, seen = [], set()
    for r, u in zip(results, origin):
        if u is None or u in seen:
            continue
        seen.add(u)
        lines.append(f"{len(lines) + 1}. {one_line(r.get('title'), 200) or urlsplit(u).hostname}\n{u}")
    if tctx.trigger == "human_message":
        tctx.urls.update(seen)  # redirect URIs and suggestion links never join
    sug = [one_line(x, 200) for x in queries]
    lines += [f"Google Search: {x}\nhttps://www.google.com/search?q={quote_plus(x)}" for x in sug[:5] if x]
    log.info("tools.search query_len=%d results_n=%d searches=%d ms=%d error=None", len(q), len(seen), n, (time.monotonic() - t0) * 1000)
    return ToolResult(ok=True, content=wrap_untrusted("\n".join(lines) or "no results", "search_results"), data={"tainted": True})
