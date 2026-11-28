"""Runs an artifact under `python -I -S -B`: `pyrun.py <root> <entry.py>` or `pyrun.py <root> -m module args`.
vendor/ is added with sys.path.insert only, never site.addsitedir, so a vendored .pth never runs (G050-05f)."""
import os
import runpy
import sys


def main(argv: list[str]) -> None:
    root = os.path.realpath(argv[0])
    sys.path.insert(0, os.path.join(root, "vendor"))
    sys.path.insert(0, root)
    if argv[1] == "-m":
        sys.argv = [argv[2]] + argv[3:]
        runpy.run_module(argv[2], run_name="__main__", alter_sys=True)
    else:
        sys.argv = [os.path.join(root, argv[1])] + argv[2:]
        runpy.run_path(sys.argv[0], run_name="__main__")


if __name__ == "__main__":
    main(sys.argv[1:])
