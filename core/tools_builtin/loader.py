"""Explicit manifest loader (spec 5.1). Never walks tools/ (it also holds smoke/ and spikes/)."""
import importlib.util

from core.config import PROJECT_ROOT
from core.settings.service import KEYS

MODULES = {
    "analysis_link": "tools/analysis/link/tool.py",
    "analysis_pdf": "tools/analysis/PDF/tool.py",
    "analysis_docs": "tools/analysis/docs/tool.py",
    "analysis_image": "tools/analysis/image/tool.py",
    "analysis_code": "tools/analysis/code/tool.py",
    "cmd": "tools/CMD/tool.py",
    "browser_chrome": "tools/browser/chrome/tool.py",
    "compression": "tools/compression/tool.py",
    "discord_music": "tools/discord/music/tool.py",
    "analysis_security": "tools/analysis/security/chat.py",
    "security_code": "tools/analysis/security/code.py",
    "security_site": "tools/analysis/security/site.py",
    "doc_create": "tools/doc/create/tool.py",
    "web_search": "tools/search/web/tool.py",
    "calc": "tools/calc/tool.py",
    "analysis_audio": "tools/analysis/audio/tool.py",
    "screen_capture": "tools/screen/capture/tool.py",
    "data_analyze": "tools/analysis/data/tool.py",
    "analysis_video": "tools/analysis/video/tool.py",
    "file_send": "tools/file/send/tool.py",
    "file_library": "tools/file/library/tool.py",
}
_KEYS = {"name", "description", "parameters", "class", "timeout_s", "setting"}


def _check(key: str, spec: dict, mod) -> str | None:
    """None when the manifest is valid, else the refusal reason."""
    if not _KEYS <= set(spec) or not set(spec) <= _KEYS | {"needs_human_trigger", "sandbox", "slots"}:
        return "bad_keys"
    if "slots" in spec and (type(spec["slots"]) is not int or not 1 <= spec["slots"] <= 4):
        return "bad_slots"
    if spec["name"] != key:
        return "name_mismatch"
    if spec["class"] not in ("read", "write"):
        return "bad_class"
    if not isinstance(spec["timeout_s"], (int, float)) or not 0 < spec["timeout_s"] <= 130:
        return "bad_timeout"
    if spec["setting"] not in KEYS:
        return "bad_setting"
    if key == "cmd" and spec.get("needs_human_trigger") is not True:
        return "cmd_needs_human_trigger"
    if not callable(getattr(mod, "run", None)):
        return "no_run"
    return None


def load(root=PROJECT_ROOT, modules=MODULES) -> tuple[dict[str, tuple[dict, object]], dict[str, str]]:
    """-> ({name: (SPEC, module)}, {name: reason}). A bad tool is skipped (the caller logs ERROR tools.load_failed)."""
    out, failed = {}, {}
    for key, rel in modules.items():
        try:
            sp = importlib.util.spec_from_file_location(f"tools_builtin_{key}", root / rel)
            mod = importlib.util.module_from_spec(sp)
            sp.loader.exec_module(mod)
            bad = _check(key, mod.SPEC, mod)
        except Exception as e:
            bad = type(e).__name__
        if bad:
            failed[key] = bad
            continue
        out[key] = (mod.SPEC, mod)
    return out, failed
