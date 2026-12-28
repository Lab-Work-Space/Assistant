"""Embedding calls of the document library, their cost record and budget gates (TASK-100 spec 7, G1T100-03 and 11).
The only place that sends text to Google for vectors. A closed gate gives None: the caller goes on with words only."""
import asyncio
import math

from core.budget import prices
from core.budget.guard import DOCS
from core.interfaces import ProviderError, Usage
from core.tools_builtin.service import clean_text

MODEL = "gemini-embedding-2"  # a new model: change here; vectors of another model are never read
DIMS = 768
MAX_BYTES = 8191  # spec 13: under 8,192 bytes; a token covers at least one byte (assumed, P-1) and Google truncates silently
BATCH = 4
RETRY_WAITS = (5, 30, 120)
QUERY_TIMEOUT_S = 12
BUILD_SHARE = 0.8  # G1T100-11: builds stop here and leave the rest of the day's ceiling to chat


def doc_text(title: str, head: str, body: str) -> str:
    return f"title: {title} > {head} | text: {body}"


def query_text(phrasing: str) -> str:
    return f"task: search result | query: {phrasing}"


def est_tokens(text: str) -> int:
    """The API returns no token count: rounded up on purpose."""
    return math.ceil(len(text.encode()) / 3)


def cost_micro(tokens: int) -> int:
    return math.ceil(tokens * prices.token_price(MODEL)[0][0] / 1_000_000)


def spend_cap_micro(tokens: int) -> int:
    """Per version: 3 times its estimate, at least 0.01 USD."""
    return max(10_000, 3 * cost_micro(tokens))


async def gate(ctx, *, vectors: bool, build: bool) -> bool:
    """True when a call may be made. The spend cap and the disk floor are the caller's (it holds the version)."""
    if not (vectors and getattr(ctx.config, "gemini_paid_tier_confirmed", False) and ctx.providers.get("google")):
        return False  # the free tier trains on inputs
    if build and getattr(getattr(ctx, "loopguard", None), "global_rule", None) is not None:
        return False
    try:
        return not await ctx.budget.over_ceiling(share=BUILD_SHARE if build else 1.0)
    except Exception:  # an unreadable ceiling closes the gate: words still work
        return False


async def _call(ctx, text: str, agent_id: str, ref: str | None) -> tuple[list[float], int]:
    if len(text.encode()) > MAX_BYTES:
        raise ProviderError("input_too_long")  # never cut silently
    tokens = est_tokens(text)
    try:
        values = await ctx.providers["google"].embed(text, model=MODEL, dims=DIMS)
    except ProviderError as e:
        if e.code == "timeout":  # G2T100-05: the request was sent and may be billed
            await ctx.budget.record(agent_id, "google", MODEL, Usage(tokens, 0), "note", ref=ref)
            e.cost_micro = cost_micro(tokens)
        raise
    await ctx.budget.record(agent_id, "google", MODEL, Usage(tokens, 0), "note", ref=ref)
    return values, cost_micro(tokens)


async def embed_parts(ctx, parts: list[tuple[str, str, str]], ref: str, *, vectors: bool,
                      sleep=asyncio.sleep) -> list[tuple[list[float], int] | ProviderError] | None:
    """Vectors for at most BATCH parts (title, head, body) of one version, ref like 'D3v12'.
    None: a gate is closed, nothing was sent. Else one item per part: (values, cost in micro-USD) or the ProviderError."""
    if len(parts) > BATCH:
        raise ValueError("too_many_parts")
    if not await gate(ctx, vectors=vectors, build=True):
        return None

    async def one(part):
        text, waits, lost = doc_text(*part), iter(RETRY_WAITS), 0
        while True:
            try:
                values, cost = await _call(ctx, text, DOCS, ref)
                return values, cost + lost
            except ProviderError as e:
                lost += getattr(e, "cost_micro", 0)
                if not e.retryable or (wait := next(waits, None)) is None:
                    e.cost_micro = lost
                    return e
            await sleep(wait)

    return await asyncio.gather(*(one(p) for p in parts))


async def query_vectors(ctx, phrasings: list[str], agent_id: str, *, vectors: bool,
                        ref: str | None = None) -> list[list[float]] | None:
    """One vector per phrasing, all within QUERY_TIMEOUT_S, or None (words only). No retry.
    vectors=False when no visible ready version has vectors, or the run has read a words-only part (G1T100-03)."""
    if not await gate(ctx, vectors=vectors, build=False):
        return None
    calls = (_call(ctx, query_text(clean_text(p)), agent_id, ref) for p in phrasings)
    try:
        got = await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), QUERY_TIMEOUT_S)
    except TimeoutError:
        return None
    return None if any(isinstance(r, BaseException) for r in got) else [values for values, _ in got]
