"""Shared harness for wave-4 parse-tool tests: fake svc that runs child.py as `python -I -S -B` without the sandbox."""
import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace as NS

from core.tools_builtin.service import BuiltinTools, ToolErr


class Svc:
    def __init__(self, tmp_path, data: bytes | None = None, ws: str | None = None):
        self.tmp, self.data, self.ws = tmp_path, data, ws
        self.pick_source = lambda a, path_required=True: BuiltinTools.pick_source(None, a, path_required)
        self.rel_path = BuiltinTools.rel_path

    def rundir(self, work=False):
        d = self.tmp / "rd"
        shutil.rmtree(d, ignore_errors=True)
        (d / "dl").mkdir(parents=True)
        if work:
            (d / "work").mkdir()
        return _Ctx(NS(root=str(d), dl=str(d / "dl"), home=str(d), tmp=str(d), work=str(d / "work") if work else None))

    async def fetch(self, tctx, rd, source, *, max_bytes, accept="*/*"):
        (self.tmp / "rd" / "dl" / "body").write_bytes(self.data)
        return {}

    async def workspace_tree(self, tctx, code):
        return self.ws

    async def parse(self, rd, tool_dir, kind, inp, extra=None, read=None, timeout=30, cpu_s=25, **kw):
        return child(tool_dir, kind, extra)


class _Ctx:
    def __init__(self, v): self.v = v
    def __enter__(self): return self.v
    def __exit__(self, *a): return False


def child(tool_dir, kind, extra) -> dict:
    p = subprocess.run([sys.executable, "-I", "-S", "-B", os.path.join(str(tool_dir), "child.py")], capture_output=True, timeout=60,
                       input=(json.dumps({"kind": kind, "input": "", "extra": extra}) + "\n").encode())
    out = json.loads(p.stdout.decode().strip().splitlines()[-1])
    if not out["ok"]:
        raise ToolErr(out["error"])
    return out


def env(svc):
    return NS(tctx=NS(), app=NS(), svc=svc)
