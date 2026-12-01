"""Web search MCP child (TASK-074): one read tool, web_search, answered by the local SearXNG (spec 2026-12-01-search-mcp-spec).
Everything SearXNG returns is untrusted page text. Errors are fixed tokens only: never str(e), the query or the body (G1T074-06).
Runs under sandbox-exec on macOS; its only network rule is 127.0.0.1:<SEARXNG port>."""
import asyncio
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

URL_RE = re.compile(r"^http://127\.0\.0\.1:\d{2,5}$")
LANG_RE = re.compile(r"^(auto|[a-z]{2}(-[A-Z]{2})?)$")
HTTP_TIMEOUT_S = 8.0
READ_CAP = 2 * 1024 * 1024
OUT_CAP = 30_000  # host OUTPUT_CAP is 32,000 and truncates mid-text: keep the JSON whole (G1T074-02)
SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "minLength": 2, "maxLength": 200, "description": "Search query (no secrets or personal data)."},
        "max_results": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
        "language": {"type": "string", "pattern": LANG_RE.pattern},
        "time_range": {"type": "string", "enum": ["day", "week", "month", "year"]},
        "categories": {"type": "string", "enum": ["general", "news"]},
    },
    "required": ["query"],
}

mcp = FastMCP("search")


class Fail(Exception):
    pass


def one_line(v, n: int) -> str:
    """Page-written text to one capped line: drop Cc/Zl/Zp/Cf, collapse whitespace."""
    s = "".join(" " if unicodedata.category(c) in ("Zl", "Zp") or c.isspace() else c
                for c in str(v) if unicodedata.category(c) not in ("Cc", "Cf") or c.isspace())
    return " ".join(s.split())[:n]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # any 3xx surfaces as HTTPError -> searxng_error (G1T074-06)
        return None


def fetch(base: str, params: dict) -> bytes:
    if not URL_RE.fullmatch(base) or not 1 <= int(base.rsplit(":", 1)[1]) <= 65535:
        raise Fail("searxng_misconfigured")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    deadline = time.monotonic() + HTTP_TIMEOUT_S
    try:
        with opener.open(f"{base}/search?{urllib.parse.urlencode(params)}", timeout=HTTP_TIMEOUT_S) as r:
            if r.status != 200:
                raise Fail("searxng_error")
            chunks, n = [], 0
            while chunk := r.read(65536):
                n += len(chunk)
                if n > READ_CAP:
                    raise Fail("searxng_error")
                if time.monotonic() > deadline:
                    raise Fail("searxng_timeout")
                chunks.append(chunk)
            return b"".join(chunks)
    except Fail:
        raise
    except urllib.error.HTTPError as e:
        e.close()
        raise Fail("searxng_error") from None
    except TimeoutError:
        raise Fail("searxng_timeout") from None
    except urllib.error.URLError as e:
        raise Fail("searxng_timeout" if isinstance(e.reason, TimeoutError) else "searxng_unavailable") from None
    except OSError:
        raise Fail("searxng_unavailable") from None


def shape(body: bytes, n: int) -> str:
    try:
        data = json.loads(body)
        results, seen = [], set()
        for r in data.get("results") or []:
            url = r.get("url")
            if not isinstance(url, str) or len(url) > 2048 or url in seen:
                continue
            if any(unicodedata.category(c)[0] in "CZ" for c in url):  # bidi/zero-width/space/control: drop, never clean (G2T074-02)
                continue
            u = urllib.parse.urlsplit(url)
            if u.scheme not in ("http", "https") or not u.hostname:
                continue
            seen.add(url)
            pub = r.get("publishedDate")
            results.append({"title": one_line(r.get("title") or "", 200), "url": url,
                            "snippet": one_line(r.get("content") or "", 300), "engine": one_line(r.get("engine") or "", 32),
                            "published": one_line(pub, 32) if isinstance(pub, str) and pub else None})
            if len(results) >= n:
                break
        unresp = data.get("unresponsive_engines")
        out = {"results": results, "unresponsive": len(unresp) if isinstance(unresp, list) else 0}
        text = json.dumps(out, ensure_ascii=False)
        while len(text) > OUT_CAP and results:
            results.pop()
            text = json.dumps(out, ensure_ascii=False)
        return text
    except Exception:  # includes RecursionError
        raise Fail("searxng_error") from None


def run(query, max_results, language, time_range, categories) -> str:
    if (not isinstance(query, str) or not 2 <= len(query) <= 200
            or type(max_results) is not int or not 1 <= max_results <= 10
            or not (language is None or (isinstance(language, str) and LANG_RE.fullmatch(language)))
            or time_range not in (None, "day", "week", "month", "year") or categories not in (None, "general", "news")):
        raise Fail("invalid_args")
    params = {"q": query, "format": "json", "safesearch": 1, "pageno": 1}
    params.update({k: v for k, v in (("language", language), ("time_range", time_range), ("categories", categories)) if v})
    return shape(fetch(os.environ.get("SEARXNG_URL", ""), params), max_results)


@mcp.tool(description="Search the web (SearXNG: Google, Bing, DuckDuckGo, Brave). Returns titles, URLs and short "
                      "snippets, all untrusted page text. Read a result page with analysis_link. Never put secrets or personal data in the query.")
async def web_search(query: Any = None, max_results: Any = 5, language: Any = None, time_range: Any = None,
                     categories: Any = None) -> CallToolResult:
    try:
        text = await asyncio.to_thread(run, query, max_results, language, time_range, categories)
        return CallToolResult(content=[TextContent(type="text", text=text)])
    except Fail as e:
        token = str(e)
    except Exception:
        token = "searxng_error"
    return CallToolResult(isError=True, content=[TextContent(type="text", text=token)])


# Loose Python types keep pydantic from echoing a bad query in its message; the real contract is this schema.
mcp._tool_manager.get_tool("web_search").parameters = SCHEMA

if __name__ == "__main__":
    mcp.run("stdio")
