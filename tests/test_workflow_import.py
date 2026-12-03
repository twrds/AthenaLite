"""A workflow file brings what the workflow needs: its agents, its Vault
folders and its scripts (src/workflowfiles.py, plan docs/PLAN-workflow-import.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from core.database import WorkflowRun, set_pref
from core.exceptions import BadRequest
from src import agents, workflowfiles, workflowrun, workflows

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}
UNITS = "import csv\ndef total(path):\n    return sum(int(r['units']) for r in csv.DictReader(open(path)))\n"
HELPER = "def label(n):\n    return f'{n} units'\n"
CODE = ("import sys\nsys.path.insert(0, 'vault/Scripts')\nimport units, helper\n"
        "print(helper.label(units.total('vault/Campaigns/Inputs/q2.csv')))\n")


def make_vault(base: Path, name: str) -> Path:
    folder = base / name
    (folder / ".obsidian").mkdir(parents=True)
    return folder


@pytest.fixture
def vault(env, db) -> Path:
    folder = make_vault(env["home"], "Vault")
    (folder / "Scripts").mkdir()
    (folder / "Scripts" / "units.py").write_text(UNITS, encoding="utf-8", newline="\n")
    (folder / "Scripts" / "helper.py").write_text(HELPER, encoding="utf-8", newline="\n")
    (folder / "Scripts" / "notes.md").write_text("Not code.", encoding="utf-8", newline="\n")
    (folder / "Scripts" / ".secret.py").write_text("hidden", encoding="utf-8", newline="\n")
    (folder / "Campaigns" / "Inputs").mkdir(parents=True)
    (folder / "Campaigns" / "Inputs" / "q2.csv").write_text("sku,units\nA,3\nB,4\n", encoding="utf-8", newline="\n")
    (folder / "Campaigns" / "Inputs" / "prep.py").write_text("print('prep')\n", encoding="utf-8", newline="\n")
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def report(db, **fields: Any):
    writer = agents.create(db, {"name": "Report writer", "instructions": "Write it.", "output": {"kind": "note", "folder": "Reports/Weekly"}})
    graph = {"nodes": [
        {"id": "sum", "kind": "python", "label": "Sum", "code": CODE, "vaultFiles": ["Scripts", "Campaigns/Inputs", "Lib/extra.py"]},
        {"id": "write", "kind": "agent", "agentId": writer.id, "label": "Write", "prompt": "{{previous}}"},
    ], "edges": [{"from": "sum", "to": "write"}]}
    return workflows.create(db, {"name": "Weekly report", "graph": graph, **fields})


def move_to_new_vault(env, db) -> Path:
    """Another computer: a fresh Vault and none of the agents."""
    fresh = make_vault(env["home"], "Other")
    set_pref(db, "vaultPath", str(fresh))
    for agent in list(db.scalars(agents.select(agents.Agent))):
        agents.delete(db, agent)
    db.commit()
    return fresh


# Export.


def test_export_carries_the_folders_and_the_scripts_and_not_the_data(db, vault) -> None:
    (vault / "Lib").mkdir()
    (vault / "Lib" / "extra.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    data, left_out = workflows.export_with_notes(db, report(db))
    assert data["version"] == 2
    assert data["vault"]["folders"] == ["Scripts", "Campaigns/Inputs", "Lib", "Reports/Weekly"]
    assert {f["path"]: f["text"] for f in data["vault"]["files"]} == {
        "Scripts/helper.py": HELPER, "Scripts/units.py": UNITS, "Campaigns/Inputs/prep.py": "print('prep')\n", "Lib/extra.py": "X = 1\n"}
    assert left_out == []


def test_export_leaves_out_what_is_too_big_or_not_text(db, vault, monkeypatch) -> None:
    (vault / "Scripts" / "big.py").write_text("x = 1\n" * 10, encoding="utf-8", newline="\n")
    (vault / "Scripts" / "bytes.py").write_bytes(b"\xff\xfe\x00")
    monkeypatch.setattr(workflowfiles, "FILE_LIMIT", 40)
    data, left_out = workflows.export_with_notes(db, report(db))
    assert "Scripts/big.py (over 1 MB)" in left_out and "Scripts/bytes.py (not a text file)" in left_out
    assert "Scripts/big.py" not in [f["path"] for f in data["vault"]["files"]]


# Import into a fresh Vault.


def test_import_on_another_computer_makes_the_agents_folders_and_scripts_and_the_workflow_runs(env, db, vault) -> None:
    data = json.loads(json.dumps(workflows.export(db, report(db))))
    fresh = move_to_new_vault(env, db)
    check = workflows.check_import(db, data)
    assert check["agents"] == {"used": [], "made": ["Report writer"], "plain": []}
    assert check["folders"] == ["Scripts", "Campaigns/Inputs", "Lib", "Reports/Weekly"]
    assert sorted(check["files"]["new"]) == ["Campaigns/Inputs/prep.py", "Scripts/helper.py", "Scripts/units.py"]
    assert check["conflicts"] == [] and check["vault"] is True
    assert not (fresh / "Scripts").exists(), "the check writes nothing"

    flow, summary = workflows.import_with_summary(db, data)
    assert (fresh / "Scripts" / "units.py").read_text() == UNITS and (fresh / "Reports" / "Weekly").is_dir()
    assert not (fresh / "Scripts" / "notes.md").exists() and not (fresh / "Campaigns" / "Inputs" / "q2.csv").exists()
    assert summary["agents"]["made"] == ["Report writer"] and "Scripts" in summary["folders"]
    writer = agents.get(db, workflows.graph_of(flow)["nodes"][1]["agentId"])
    assert writer.name == "Report writer" and agents.output_of(writer)["folder"] == "Reports/Weekly"

    # The data is the person's own: they add it, and the Python step runs on the imported scripts.
    (fresh / "Campaigns" / "Inputs" / "q2.csv").write_text("sku,units\nA,3\nB,4\n", encoding="utf-8", newline="\n")
    (fresh / "Lib").mkdir(exist_ok=True)
    (fresh / "Lib" / "extra.py").write_text("X = 1\n", encoding="utf-8", newline="\n")
    only_python = workflows.create(db, {"name": "Sum only", "graph": {"nodes": [workflows.graph_of(flow)["nodes"][0]], "edges": []}})
    run = workflowrun.start(db, only_python.id, "Count")
    assert workflowrun.wait(run.id, 30)
    db.expire_all()
    done = db.get(WorkflowRun, run.id)
    assert done.status == "done", done.error
    assert json.loads(done.steps_json)["sum"]["answer"] == "7 units"


def test_an_agent_the_file_names_but_does_not_carry_is_made_plain(env, db, vault) -> None:
    data = json.loads(json.dumps(workflows.export(db, report(db))))
    data["agents"] = []
    move_to_new_vault(env, db)
    assert workflows.check_import(db, data)["agents"] == {"used": [], "made": [], "plain": ["Report writer"]}
    flow, summary = workflows.import_with_summary(db, data)
    plain = agents.get(db, workflows.graph_of(flow)["nodes"][1]["agentId"])
    assert plain.name == "Report writer" and plain.instructions == "" and agents.abilities_of(plain)["vault_read"] is True
    assert summary["agents"]["plain"] == ["Report writer"]
    assert workflows.to_dict(flow, known=workflows.agents_by_id(db))["problems"] == []


def test_an_agent_already_here_is_used(db, vault) -> None:
    data = json.loads(json.dumps(workflows.export(db, report(db))))
    assert workflows.check_import(db, data)["agents"]["used"] == ["Report writer"]
    flow, _summary = workflows.import_with_summary(db, data)
    assert len(list(db.scalars(agents.select(agents.Agent)))) == 1


def test_no_vault_imports_the_workflow_and_skips_the_files(env, db, vault) -> None:
    data = json.loads(json.dumps(workflows.export(db, report(db))))
    set_pref(db, "vaultPath", "")
    db.commit()
    check = workflows.check_import(db, data)
    assert check["vault"] is False and check["skipped"] == 4 + 3
    flow, summary = workflows.import_with_summary(db, data)
    assert flow.name and summary["vault"] is False and summary["files"] == []


# A folder whose scripts are already there with other text.


def changed_file(db, vault) -> dict[str, Any]:
    data = json.loads(json.dumps(workflows.export(db, report(db))))
    (vault / "Scripts" / "units.py").write_text("# mine\n" + UNITS, encoding="utf-8", newline="\n")
    return data


def test_the_check_names_the_folder_and_offers_a_copy(db, vault) -> None:
    data = changed_file(db, vault)
    check = workflows.check_import(db, data)
    assert check["conflicts"] == [{"folder": "Scripts", "files": ["Scripts/units.py"], "copy": "Scripts 2", "canCopy": True}]
    assert "Scripts/helper.py" in check["files"]["same"]


def test_keep_both_copies_the_folder_and_points_the_workflow_at_the_copy(db, vault) -> None:
    data = changed_file(db, vault)
    flow, summary = workflows.import_with_summary(db, data, {"Scripts": "both"})
    assert (vault / "Scripts" / "units.py").read_text().startswith("# mine"), "theirs is untouched"
    assert (vault / "Scripts 2" / "units.py").read_text() == UNITS
    assert (vault / "Scripts 2" / "notes.md").read_text() == "Not code.", "the copy keeps their other files"
    assert not (vault / "Scripts 2" / ".secret.py").exists()
    node = workflows.graph_of(flow)["nodes"][0]
    assert node["vaultFiles"] == ["Scripts 2", "Campaigns/Inputs", "Lib/extra.py"]
    assert "sys.path.insert(0, 'vault/Scripts 2')" in node["code"]
    assert summary["copies"] == [{"folder": "Scripts", "copy": "Scripts 2"}] and summary["steps"] == ["Sum"]


def test_keep_both_is_the_default(db, vault) -> None:
    data = changed_file(db, vault)
    workflows.import_workflow(db, data)
    assert (vault / "Scripts 2" / "units.py").read_text() == UNITS


def test_replace_overwrites_their_scripts_and_keeps_the_rest(db, vault) -> None:
    data = changed_file(db, vault)
    flow, summary = workflows.import_with_summary(db, data, {"Scripts": "replace"})
    assert (vault / "Scripts" / "units.py").read_text() == UNITS and (vault / "Scripts" / "notes.md").exists()
    assert not (vault / "Scripts 2").exists() and summary["replaced"] == ["Scripts"]
    assert workflows.graph_of(flow)["nodes"][0]["vaultFiles"][0] == "Scripts"


def test_use_mine_writes_nothing_there(db, vault) -> None:
    data = changed_file(db, vault)
    _flow, summary = workflows.import_with_summary(db, data, {"Scripts": "mine"})
    assert (vault / "Scripts" / "units.py").read_text().startswith("# mine") and summary["kept"] == ["Scripts"]
    assert "Scripts/units.py" not in summary["files"]


def test_a_folder_too_big_to_copy_must_be_replaced_or_kept(db, vault, monkeypatch) -> None:
    data = changed_file(db, vault)
    monkeypatch.setattr(workflowfiles, "COPY_LIMIT", 10)
    check = workflows.check_import(db, data)
    assert check["conflicts"][0]["canCopy"] is False and check["conflicts"][0]["why"] == "Over 100 MB, too big to copy."
    with pytest.raises(BadRequest, match="cannot be copied. Choose Replace or Use mine."):
        workflows.import_workflow(db, data, {"Scripts": "both"})
    with pytest.raises(BadRequest, match="Choose Keep both, Replace or Use mine"):
        workflows.import_workflow(db, data, {"Scripts": "maybe"})


def test_the_code_rewrite_touches_only_that_folder() -> None:
    graph = {"nodes": [{"id": "p", "kind": "python", "label": "P", "vaultFiles": ["Scripts", "Scripts/lib", "Scriptsmore"],
                        "code": "a = 'vault/Scripts'\nb = \"vault/Scripts/x.py\"\nc = 'vault/Scriptsmore'\nd = 'vault/Scripts 2'\n"}]}
    out, changed = workflowfiles.rewrite(graph, {"Scripts": "Scripts 3"})
    node = out["nodes"][0]
    assert node["vaultFiles"] == ["Scripts 3", "Scripts 3/lib", "Scriptsmore"] and changed == ["P"]
    assert node["code"] == "a = 'vault/Scripts 3'\nb = \"vault/Scripts 3/x.py\"\nc = 'vault/Scriptsmore'\nd = 'vault/Scripts 2'\n"


# Refusals.


def base_file(**vault_part: Any) -> dict[str, Any]:
    return {"format": "project-athena-workflow", "version": 2, "name": "X",
            "graph": {"nodes": [{"id": "p", "kind": "python", "label": "P", "code": "print(1)"}], "edges": []},
            "agents": [], "vault": {"folders": [], "files": [], **vault_part}}


@pytest.mark.parametrize(("part", "message"), [
    ({"folders": ["../Desktop"]}, "is not a path inside the Vault"),
    ({"folders": ["~/notes"]}, "is not a path inside the Vault"),
    ({"folders": [".obsidian/plugins"]}, "Obsidian's own folders"),
    ({"files": [{"path": "C:/x.py", "text": ""}]}, "is not a path inside the Vault"),
    ({"files": [{"path": "a.py"}]}, "needs a path and its text"),
    ({"files": [{"path": "a.py", "text": "1"}, {"path": "A.py", "text": "2"}]}, "twice"),
    ({"files": [{"path": "a.py", "text": "x" * 1_000_001}]}, "over 1 MB"),
])
def test_paths_and_sizes_in_the_file_are_checked(db, vault, part, message) -> None:
    with pytest.raises(BadRequest, match=message):
        workflows.check_import(db, base_file(**part))
    assert not (vault / "a.py").exists()


def test_a_version_1_file_still_imports(db, vault) -> None:
    old = {"format": "project-athena-workflow", "version": 1, "name": "Old",
           "graph": {"nodes": [{"id": "p", "kind": "python", "label": "P", "code": "print(1)"}], "edges": []}, "agents": []}
    flow, summary = workflows.import_with_summary(db, old)
    assert flow.name == "Old" and summary["files"] == [] and summary["folders"] == []


def test_the_routes(client, vault, db) -> None:
    flow = report(db)
    exported = client.get(f"/api/workflows/{flow.id}/export")
    assert json.loads(exported.headers["x-left-out"]) == []
    data = exported.json()
    (vault / "Scripts" / "units.py").write_text("# mine\n", encoding="utf-8", newline="\n")
    check = client.post("/api/workflows/import/check", json={"workflow": data}).json()["check"]
    assert check["conflicts"][0]["folder"] == "Scripts" and check["name"] == "Weekly report" and check["steps"] == 2
    made = client.post("/api/workflows/import", json={"workflow": data, "choices": {"Scripts": "replace"}}).json()
    assert made["workflow"]["name"] == "Weekly report 2" and made["summary"]["replaced"] == ["Scripts"]
    assert client.post("/api/workflows/import/check", json={"workflow": {"format": "nope"}}).status_code == 400
