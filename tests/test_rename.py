"""Athena Lite became Project Athena in 0.5.0 (docs/PLAN-project-athena.md, part 1).

The old name is gone from everything a person or a model sees. What people
already have keeps working: the data folder moves to its new name once, the
old setting names are still read, and files exported before still import.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from core import config
from src import agents, workflows

ROOT = Path(__file__).resolve().parent.parent

#: History and the rename's own code may say the old name.
ALLOWED = (
    "docs/PLAN",
    "docs/mockups/",
    "tests/test_rename.py",
)


#: Lines that may name it: the move, the relay's header, and the README's one line on the rename.
KEPT = ("OLD_APP_NAME", "X-Athena-Lite", "was called Athena Lite")


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.splitlines() if not f.startswith(ALLOWED)]


def test_the_old_name_is_gone_from_what_people_and_models_see() -> None:
    found = []
    for name in _tracked():
        path = ROOT / name
        if not path.is_file() or path.suffix in {".png", ".ico", ".icns", ".jpg", ".woff2", ".gif"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if re.search(r"Athena[ -]Lite|AthenaLite", line) and not any(ok in line for ok in KEPT):
                found.append(f"{name}:{number}: {line.strip()[:100]}")
    assert not found, "\n".join(found)


def test_the_name_is_project_athena() -> None:
    assert config.APP_NAME == "Project Athena"
    conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text())
    assert conf["productName"] == "Project Athena" and conf["mainBinaryName"] == "project-athena"
    # The identifier stays: a new one would make the update a different app.
    assert conf["identifier"] == "app.athenalite.desktop"
    endpoint = conf["plugins"]["updater"]["endpoints"][0]
    assert endpoint == "https://github.com/twrds/ProjectAthena/releases/latest/download/latest.json"


def test_the_new_setting_names_win_and_the_old_ones_still_work(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("PROJECT_ATHENA_DATA_DIR", raising=False)
    monkeypatch.setenv("ATHENA_LITE_DATA_DIR", str(tmp_path / "old"))
    monkeypatch.setenv("ATHENA_LITE_PORT", "7311")
    try:
        assert config.reload().data_dir == tmp_path / "old" and config.settings.port == 7311
        monkeypatch.setenv("PROJECT_ATHENA_DATA_DIR", str(tmp_path / "new"))
        monkeypatch.setenv("PROJECT_ATHENA_PORT", "7322")
        assert config.reload().data_dir == tmp_path / "new" and config.settings.port == 7322
        monkeypatch.setenv("PROJECT_ATHENA_DOCKER", "0")
        monkeypatch.setenv("ATHENA_LITE_DOCKER", "1")
        assert config.env("DOCKER") == "0"
        monkeypatch.setenv("PROJECT_ATHENA_PORT", "  ")
        assert config.env("PORT") == "7311", "an empty new name falls back to the old one"
    finally:
        monkeypatch.delenv("PROJECT_ATHENA_DATA_DIR", raising=False)
        monkeypatch.delenv("PROJECT_ATHENA_PORT", raising=False)
        monkeypatch.delenv("PROJECT_ATHENA_DOCKER", raising=False)
        monkeypatch.undo()
        config.reload()


def test_the_data_folders_by_system(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(config.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(config.sys, "platform", "darwin")
    assert config.default_data_dir() == tmp_path / "Library" / "Application Support" / "Project Athena"
    assert config.old_data_dir() == tmp_path / "Library" / "Application Support" / "Athena Lite"


def _old_folder(old: Path) -> None:
    (old / "logs").mkdir(parents=True)
    (old / "athena-lite.db").write_text("db")
    (old / ".app_key").write_text("key")
    (old / "logs" / "backend.log").write_text("old log")


def test_the_data_folder_moves_to_its_new_name(tmp_path) -> None:
    old, new = tmp_path / "Athena Lite", tmp_path / "Project Athena"
    _old_folder(old)
    assert config.move_old_data(new, old) is True
    assert not old.exists()
    assert (new / "athena-lite.db").read_text() == "db" and (new / ".app_key").read_text() == "key"
    assert config.move_old_data(new, old) is False, "only once"


def test_it_moves_in_beside_the_desktop_app_s_own_log(tmp_path) -> None:
    old, new = tmp_path / "Athena Lite", tmp_path / "Project Athena"
    _old_folder(old)
    (new / "logs").mkdir(parents=True)
    (new / "logs" / "shell.log").write_text("new log")
    assert config.move_old_data(new, old) is True
    assert (new / "athena-lite.db").read_text() == "db"
    assert (new / "logs" / "shell.log").read_text() == "new log"
    assert (new / "logs" / "backend.log").read_text() == "old log"
    assert not old.exists()


def test_a_new_folder_with_its_own_data_is_never_replaced(tmp_path) -> None:
    old, new = tmp_path / "Athena Lite", tmp_path / "Project Athena"
    _old_folder(old)
    new.mkdir()
    (new / "athena-lite.db").write_text("newer")
    assert config.move_old_data(new, old) is False
    assert (new / "athena-lite.db").read_text() == "newer" and (old / "athena-lite.db").exists()


def test_nothing_to_move(tmp_path) -> None:
    assert config.move_old_data(tmp_path / "Project Athena", tmp_path / "Athena Lite") is False
    assert not (tmp_path / "Project Athena").exists()


@pytest.mark.parametrize("module, old", [(agents, "athena-lite-agent"), (workflows, "athena-lite-workflow")])
def test_files_exported_before_the_rename_still_import(module, old) -> None:
    assert module.EXPORT_FORMAT.startswith("project-athena-")
    assert old in module.OLD_FORMATS


def test_an_agent_file_from_before_the_rename_imports(db) -> None:
    made = agents.import_agent(db, {"format": "athena-lite-agent", "version": 1, "name": "Helper",
                                    "instructions": "Help."})
    assert made.name.startswith("Helper")
    with pytest.raises(Exception, match="not a Project Athena agent"):
        agents.import_agent(db, {"format": "something-else", "name": "x"})


def test_a_workflow_file_from_before_the_rename_reads(db) -> None:
    exported = workflows.export(db, workflows.create(db, {"name": "Flow"}))
    exported["format"] = "athena-lite-workflow"
    assert workflows.read_file(exported)["name"] == "Flow"
