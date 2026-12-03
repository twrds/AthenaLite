# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Project Athena backend.

    python -m PyInstaller --noconfirm desktop/project-athena.spec

`desktop/build.sh` runs exactly that. Choices that matter:

- **One folder, not one file.** A one-file program unpacks itself to a temp
  folder on every start: slower, and the pattern virus scanners score worst.
  The folder ships inside the app bundle, so nobody sees it.
- **Named imports, not everything.** FastAPI, uvicorn and Graphify import parts
  of themselves by name at run time, which the analysis cannot see; those
  are listed below.
- **The same program is the app's Python.** The Python sandbox and Graphify
  start `sys.executable` (see desktop/backend.py), so scripts get the whole
  standard library and the office packages the run_python tool promises.

Paths: PyInstaller puts every bundled module under `sys._MEIPASS` (the
`_internal` folder), so `app.py`'s `static/` and `src/`'s prompts, app kit and
relay are bundled at the same relative places.
"""

import importlib.metadata
import importlib.util
import os
import sys

from packaging.requirements import Requirement
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

REPO = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 - set by PyInstaller

#: 'arm64' on the macOS release runner. Anywhere else: this machine's own.
TARGET_ARCH = os.environ.get("ATHENA_LITE_TARGET_ARCH") or None

#: Left out of the standard library scripts may import: GUI toolkits, the test
#: suite, IDLE, pip's bootstrap and other things a script has no use for.
STDLIB_LEFT_OUT = {
    "tkinter", "turtle", "turtledemo", "idlelib", "test", "ensurepip", "lib2to3", "pydoc_data",
    "antigravity", "this", "__phello__",
}


def script_stdlib() -> list[str]:
    names: list[str] = []
    for name in sorted(sys.stdlib_module_names):
        if name.startswith("_") or name in STDLIB_LEFT_OUT:
            continue
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            continue
        if spec is None:
            continue  # another system's module (winreg on macOS, ...)
        if spec.submodule_search_locations:
            names += collect_submodules(name, filter=lambda sub: ".test" not in sub and ".tests" not in sub)
        else:
            names.append(name)
    return names


def graphify_grammars() -> list[str]:
    """The tree-sitter grammars Graphify depends on: it imports them by name."""
    names = []
    for raw in importlib.metadata.distribution("graphifyy").requires or []:
        req = Requirement(raw)
        if req.name.startswith("tree-sitter-") and (req.marker is None or req.marker.evaluate({"extra": ""})):
            names.append(req.name.replace("-", "_"))
    return names


hiddenimports = [
    # uvicorn picks its loop, protocols and lifespan by name.
    *collect_submodules("uvicorn"),
    "uvloop", "httptools", "websockets", "watchfiles", "dotenv",
    # FastAPI imports python-multipart only when a form arrives.
    "multipart", "python_multipart",
    # The app's own modules, several imported inside functions.
    *collect_submodules("core"),
    *collect_submodules("src"),
    *collect_submodules("routes"),
    # Graphify, run as `-m graphify` (src/graph.py), with its grammars and the
    # model clients its "With AI" mode uses.
    *collect_submodules("graphify"),
    "tree_sitter",
    *graphify_grammars(),
    "openai",
    "anthropic",
    "markdownify",
    "networkx",
    "rapidfuzz",
    "yaml",
    # What run_python promises scripts, whole.
    *collect_submodules("openpyxl"),
    *collect_submodules("docx"),
    *collect_submodules("pptx"),
    *collect_submodules("pypdf"),
    *collect_submodules("pypdfium2"),
    *collect_submodules("pypdfium2_raw"),
    *collect_submodules("PIL"),
    *script_stdlib(),
]
if sys.platform == "win32":
    # Outlook on this PC talks to classic Outlook over COM.
    hiddenimports += ["win32com", "win32com.client", "pythoncom", "pywintypes"]

datas = [
    (os.path.join(REPO, "static"), "static"),
    (os.path.join(REPO, "src", "prompts"), os.path.join("src", "prompts")),
    (os.path.join(REPO, "src", "appkit"), os.path.join("src", "appkit")),
    # The Claude Desktop relay: copied into the extension it builds.
    (os.path.join(REPO, "src", "claude", "relay.js"), os.path.join("src", "claude")),
    # Graphify's own files, and its version (src/graph.py asks for it).
    *collect_data_files("graphify"),
    *copy_metadata("graphifyy"),
    # python-docx and python-pptx open a default template to make a document.
    *collect_data_files("docx"),
    *collect_data_files("pptx"),
    # The certificate bundle httpx uses.
    *collect_data_files("certifi"),
    # PDFium draws PDF pages for look_at; pypdfium2 reads its version files at import.
    *collect_data_files("pypdfium2"),
    *collect_data_files("pypdfium2_raw"),
]

a = Analysis(  # noqa: F821
    [os.path.join(REPO, "desktop", "backend.py")],
    pathex=[REPO],
    binaries=[*collect_dynamic_libs("pypdfium2_raw")],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "_pytest", "ruff", "PyInstaller", "pip", "setuptools", "wheel"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    # UTF-8 everywhere, as on macOS and Linux: Windows would use its code page.
    # The spelling PyInstaller documents ("X utf8"); "X utf8_mode=1" was ignored.
    [("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="project-athena-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # packed programs are another thing virus scanners distrust
    console=True,  # the desktop app reads its output; it never shows a console
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=TARGET_ARCH,
    codesign_identity=None,  # signing is a separate, optional release step
    entitlements_file=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="project-athena-backend",
)
