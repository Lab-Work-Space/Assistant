import pytest

from core.tools_builtin import pins


def pytest_configure(config):
    config.addinivalue_line("markers", "live_browser: needs the pinned chrome-headless-shell and Playwright (skips without them)")


@pytest.fixture
def pinned():
    for n in ("browser", "playwright"):
        if pins.verify(n) is None:
            pytest.skip(f"{n} not installed")
