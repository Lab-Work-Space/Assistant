"""Prices in micro-USD. Token models: (per 1M input, per 1M output). Unit models: per image / TTS char / STT second.
Sources checked 2026-11-24: Anthropic model table (cached 2026-11-03) and aistudio.google.com/docs/pricing (paid tier).
Gemini 3.8 Flash and TTS use the list price that starts 2027-01-01 (2x the 2026 promo) so budgets never under-count.
shortcut: STT price and the TTS per-char conversion are estimates, verify after TASK-002."""
TOKEN = {
    "gemini-3.8-flash": (1_500_000, 7_500_000),       # $0.75 / $3.75 until 2026-12-31
    "gemini-3.1-flash-lite": (250_000, 1_500_000),
    "claude-opus-5-6": (4_000_000, 20_000_000),
    "claude-sonnet-5-6": (2_000_000, 10_000_000),
    "claude-opus-5-5": (4_000_000, 20_000_000),
    "claude-sonnet-5-5": (2_000_000, 10_000_000),
    "claude-haiku-5-5": (100_000, 500_000),            # prompts <= 100K tokens ($0.50 / $2.50 beyond)
    "gemini-embedding-2": (200_000, 0),               # TASK-100, input only
}
# TASK-078 (G1T078-06): (read, write) micro-USD per 1M cache tokens, keys equal TOKEN keys. Anthropic: platform.claude.com prompt-caching,
# 2026-12-02. Gemini implicit cache has no write fee; flash-lite has no listed discount. Unknown or missing model: never under-count.
CACHE = {
    "claude-opus-5-6": (200_000, 5_000_000),
    "claude-sonnet-5-6": (100_000, 2_500_000),
    "claude-opus-5-5": (200_000, 5_000_000),
    "claude-sonnet-5-5": (100_000, 2_500_000),
    "claude-haiku-5-5": (10_000, 125_000),
    "gemini-3.8-flash": (150_000, 1_666_667),  # TASK-079 explicit cache write = input 1_500_000 + ceil(storage x TTL/3600)
    "gemini-3.1-flash-lite": (250_000, 0),
    "gemini-embedding-2": (200_000, 0),
}
# TASK-079: micro-USD per 1M tokens per hour; aistudio.google.com/docs/pricing checked 2026-12-02 (2027 list price $1.00).
CACHE_STORAGE = {"gemini-3.8-flash": 1_000_000}
EXPLICIT_CACHE_TTL_S = 600
CACHE_UNKNOWN = (4_000_000, 5_000_000)
UNIT = {
    "image": {"default": 67_000, "gemini-3.1-flash-image": 67_000},  # 1K image $0.067 (2K $0.101, 4K $0.151)
    "tts": {"default": 30, "gemini-3.8-flash-tts": 30},
    "stt": {"default": 100, "gemini-3.8-flash": 100, "cloud-stt-v1": 400},  # assumed; verify after TASK-002
}
# Grounding with Google Search (G063-03): (billing unit, micro-USD per unit) per model family. Gemini 3 bills per search query,
# 2.5 and older per grounded prompt. Pricing page (ai.google.dev/gemini-api/docs/pricing) values as cited by Gate 1; see the P-WS2 report.
# Google AI Studio pricing, checked 2026-11-30: Gemini 3+ $14 per 1,000 search queries; 2.5 $35 per 1,000 grounded prompts. 2.0 not listed: refused.
SEARCH = {"gemini-3": ("query", 14_000), "gemini-2.5": ("prompt", 35_000)}
_MAX_TOKEN = (max(p[0] for p in TOKEN.values()), max(p[1] for p in TOKEN.values()))


def token_price(model: str) -> tuple[tuple[int, int], bool]:
    """Returns (price, known). Unknown model is charged the highest price in the table."""
    p = TOKEN.get(model)
    return (p, True) if p else (_MAX_TOKEN, False)


def cache_price(model: str) -> tuple[int, int]:
    return CACHE.get(model, CACHE_UNKNOWN)


def unit_price(purpose: str, model: str) -> tuple[int, bool]:
    t = UNIT[purpose]
    p = t.get(model)
    return (p, True) if p is not None else (max(t.values()), False)


def search_family(model: str) -> str | None:
    """Billing unit ('query' | 'prompt') of the model's family, or None for a family outside the table."""
    f = next((v for k, v in SEARCH.items() if model.startswith(k)), None)
    return f[0] if f else None


def search_fee(model: str) -> tuple[int, bool]:
    f = next((v for k, v in SEARCH.items() if model.startswith(k)), None)
    return (f[1], True) if f else (max(v[1] for v in SEARCH.values()), False)
