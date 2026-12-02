"""TASK-080 tester additions: extra SVG bypasses, realistic tool SVGs, mutation-survivor kills, units billing."""
import pytest

from core.tools_builtin.service import ToolErr
from tests.test_image_ref import h  # noqa: F401  (fixture)
from tools.file.send.tool import svg_check

N = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'


def S(body, extra=""):
    return f'<svg {N} {extra}>{body}</svg>'


BAD = {
    "xlink entity js": S('<use xlink:href="java&#x73;cript:alert(1)"/>'),
    "xlink tab js": S('<use xlink:href="java&#9;script:alert(1)"/>'),
    "xlink upper": S('<use xlink:HREF="javascript:1"/>'),
    "style data svg": S("<style>.a{fill:url(data:image/svg+xml;base64,AAAA)}</style>"),
    "style attr data svg": S('<rect style="fill:url(data:image/svg+xml,%3Csvg/%3E)"/>'),
    "use external": S('<use href="https://evil/x.svg#a"/>'),
    "use relative": S('<use href="x.svg#a"/>'),
    "image http": S('<image href="http://evil/x.png"/>'),
    "image data svg": S('<image href="data:image/svg+xml;base64,AAAA"/>'),
    "mixed case ns": '<svg xmlns="HTTP://www.w3.org/2000/svg"><rect/></svg>',
    "xml:base": S('<use xml:base="https://evil/" href="#a"/>'),
    "feImage": S('<filter><feImage href="https://x"/></filter>'),
    "font-face src": S("<style>@font-face{src:url(https://x)}</style>"),
    "fill url http": S('<rect fill="url(https://x/a#b)"/>'),
    "cdata split import": S("<style>@im<![CDATA[port]]> url(x);</style>"),
    "bare doctype": '<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>',  # kills handler-removal mutant
    "pi": '<?xml-stylesheet href="x"?><svg xmlns="http://www.w3.org/2000/svg"/>',
    "js in plain attr": S('<rect fill="javascript:alert(1)"/>'),  # kills javascript: check mutant
    "js split ws": S('<rect fill="java&#10;script:alert(1)"/>'),  # kills whitespace-strip mutant
    "foreign ns attr": S('<rect foo:bar="1" xmlns:foo="urn:x"/>'),  # kills namespace-attr mutant
    "mask url ws": S('<rect mask="url( &#10; http://x)"/>'),
}

OK = {
    "illustrator": '<?xml version="1.0" encoding="utf-8"?><!-- Generator: Adobe Illustrator --><svg version="1.1" id="Layer_1" '
                   + N + ' x="0px" y="0px" viewBox="0 0 100 100" style="enable-background:new 0 0 100 100;" xml:space="preserve">'
                   '<style type="text/css">.st0{fill:#F00;}.st1{fill:url(#g);}</style><linearGradient id="g" x1="0" x2="1">'
                   '<stop offset="0" style="stop-color:#FFF"/></linearGradient><path class="st0" d="M0 0L10 10"/></svg>',
    "figma": '<svg width="24" height="24" fill="none" xmlns="http://www.w3.org/2000/svg"><g clip-path="url(#c)">'
             '<path d="M1 1" fill="url(#p)"/></g><defs><linearGradient id="p"><stop stop-color="#fff"/></linearGradient>'
             '<clipPath id="c"><rect width="24" height="24"/></clipPath></defs></svg>',
    "figma filter": '<svg width="24" height="24" xmlns="http://www.w3.org/2000/svg"><g filter="url(#f)"><rect width="1" height="1"/></g>'
                    '<defs><filter id="f" color-interpolation-filters="sRGB"><feFlood flood-opacity="0"/><feColorMatrix type="matrix"/>'
                    '<feOffset dy="4"/><feGaussianBlur stdDeviation="2"/><feBlend mode="normal"/></filter></defs></svg>',
    "css media + fonts": '<svg xmlns="http://www.w3.org/2000/svg"><style>text{font-family:"Inter",sans-serif}'
                         '@media (max-width:5px){rect{fill:red}}</style><text>Hi</text></svg>',
    "raster href": S('<image xlink:href="data:image/png;base64,iVBOR"/>'),
    "prefixed svg ns": '<svg:svg xmlns:svg="http://www.w3.org/2000/svg"><svg:rect/></svg:svg>',
}


@pytest.mark.parametrize("k", BAD)
def test_extra_bypass_refused(k):
    with pytest.raises(ToolErr) as e:
        svg_check(BAD[k])
    assert e.value.token == "file_active_content"


@pytest.mark.parametrize("k", OK)
def test_realistic_svg_passes(k):
    svg_check(OK[k])


async def test_image_edit_bills_one_unit(h, monkeypatch):  # noqa: F811
    x = h()
    got = []
    orig = x.b.record

    async def rec(*a, **kw):
        got.append(kw.get("units"))
        return await orig(*a, **kw)
    monkeypatch.setattr(x.b, "record", rec)
    r = await x.go({"prompt": "p", "attachment": "a1"})
    assert r.ok and got == [1]
