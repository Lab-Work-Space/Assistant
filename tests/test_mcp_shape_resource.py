"""S1: github get_file_contents returns [TextContent status, EmbeddedResource(file text)]; the file text must reach the model."""
from types import SimpleNamespace as NS

import mcp.types as mt

from core.mcp.host import McpHost

CALC = '"""Tiny calculator."""\n\n\ndef add(a: float, b: float) -> float:\n    return a + b\n'


def test_embedded_text_resource_is_kept():  # shape captured from the real github-mcp-server 2.2.0, calc.py in the public ai-sandbox repo
    res = mt.CallToolResult(content=[
        mt.TextContent(type="text", text="successfully downloaded text file (SHA: 4af1d69)"),
        mt.EmbeddedResource(type="resource", resource=mt.TextResourceContents(
            uri="repo://Lab-Work-Space/ai-sandbox/sha/0567db2/contents/calc.py", mimeType="text/plain; charset=utf-8", text=CALC))])
    ok, text = McpHost._shape(None, NS(cfg=NS(name="github")), res)
    assert ok and CALC in text and "omitted" not in text


def test_blob_resource_still_omitted():
    res = mt.CallToolResult(content=[mt.EmbeddedResource(type="resource", resource=mt.BlobResourceContents(
        uri="repo://x/y", blob="AAAA"))])
    assert McpHost._shape(None, NS(cfg=NS(name="github")), res) == (True, "[resource omitted]")
