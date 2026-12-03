"""The packaged backend's entry point: PyInstaller freezes this file into
`project-athena-backend` (see project-athena.spec).

Started with no Python options, it is Project Athena (`app.main()`, with the
desktop app's `ATHENA_LITE_DESKTOP=1`). A packaged app has no other Python, so
the same program also stands in for `python` where the app starts one, through
`sys.executable`:

    project-athena-backend -I script.py ...   the Python sandbox (src/sandbox.py)
    project-athena-backend -m graphify ...    the knowledge graph (src/graph.py)
    project-athena-backend -c "code" ...

Options that change nothing here (-I, -u, -E, -s, -B, -P) are accepted and
skipped. Scripts get the standard library and the packages the app ships.
"""

from __future__ import annotations

import multiprocessing
import runpy
import sys
import traceback

#: Python options taken and ignored: the frozen program is always isolated
#: (it reads no PYTHON* variables and no user site folder) and unbuffered
#: output makes no difference to a helper whose output is read when it ends.
IGNORED = {"-I", "-u", "-E", "-s", "-B", "-P", "-S"}


def python_args(argv: list[str]) -> tuple[str, str, list[str]] | None:
    """(kind, target, rest) when `argv` reads as a Python command line:
    kind is "module", "code" or "script". None means: start the app."""
    args = list(argv)
    seen_option = False
    while args and args[0] in IGNORED:
        args.pop(0)
        seen_option = True
    if len(args) >= 2 and args[0] == "-m":
        return "module", args[1], args[2:]
    if len(args) >= 2 and args[0] == "-c":
        return "code", args[1], args[2:]
    if seen_option and args and not args[0].startswith("-"):
        return "script", args[0], args[1:]
    return None


def run_python(kind: str, target: str, rest: list[str]) -> int:
    """Run like `python`, and return its exit code."""
    try:
        if kind == "module":
            sys.argv = [target, *rest]
            runpy.run_module(target, run_name="__main__", alter_sys=True)
        elif kind == "code":
            sys.argv = ["-c", *rest]
            exec(compile(target, "<string>", "exec"), {"__name__": "__main__", "__builtins__": __builtins__})  # noqa: S102
        else:
            sys.argv = [target, *rest]
            runpy.run_path(target, run_name="__main__")
    except SystemExit as done:
        code = done.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except BaseException:  # noqa: BLE001 - shown as Python shows it
        traceback.print_exc()
        return 1
    return 0


def main() -> None:
    # Child processes of a frozen program (multiprocessing) start through here.
    multiprocessing.freeze_support()
    command = python_args(sys.argv[1:])
    if command is not None:
        code = run_python(*command)
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(code)
    import app

    app.main()


if __name__ == "__main__":
    main()
