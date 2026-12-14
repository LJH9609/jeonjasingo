import json

import pytest

from wetax import ego


def test_builds_separate_utf8_rounds_without_shell_interpolation(tmp_path, monkeypatch):
    monkeypatch.setattr(ego.shutil, "which", lambda name: "C:/tools/ego-browser.exe")
    config = {"action": "prepare", "filing": "C:/가상/이름 $(x) ' 한글.Y13"}
    first = ego.command(config, tmp_path / "작업")
    second = ego.command(config, tmp_path / "작업")
    assert first[:3] == ["C:/tools/ego-browser.exe", "nodejs", "-e"]
    assert first != second and "$(x)" not in first[-1]
    rounds = list((tmp_path / "작업").iterdir())
    assert len(rounds) == 2
    for folder in rounds:
        assert json.loads((folder / "input.json").read_text(encoding="utf-8")) == config
        assert "await run(config, message => console.log(message))" in (folder / "entry.mjs").read_text(encoding="utf-8")


def test_missing_ego_is_an_error_without_creating_work_files(tmp_path, monkeypatch):
    monkeypatch.setattr(ego.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="Ego Lite"):
        ego.command({}, tmp_path / "작업")
    assert not (tmp_path / "작업").exists()


def test_ego_cannot_be_used_for_live_submission(tmp_path, monkeypatch):
    monkeypatch.setattr(ego.shutil, "which", lambda name: "fake-ego")
    for action in ("run", "submit"):
        with pytest.raises(ValueError, match="검증 전용"):
            ego.command({"browser": "ego", "action": action}, tmp_path)


def test_chrome_command_uses_node_and_the_shared_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(ego.shutil, "which", lambda name: "C:/tools/node.exe")
    monkeypatch.setattr(ego.wetax_browser, "resolve_python", lambda preferred=None: "C:/Python312/python.exe")
    runtime = tmp_path / "runtime" / "runtime.mjs"
    package = runtime.parent / "node_modules/playwright-core/package.json"
    package.parent.mkdir(parents=True)
    package.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ego, "RUNTIME", runtime)
    args = ego.command({"browser": "chrome", "action": "run", "python_executable": "C:/Python314/python.exe"}, tmp_path)
    assert args[0] == "C:/tools/node.exe" and len(args) == 2
    entry = next(tmp_path.glob("*/entry.mjs")).read_text(encoding="utf-8")
    assert "chromeDriver" in entry and "await run(config" in entry
    payload = json.loads(next(tmp_path.glob("*/input.json")).read_text(encoding="utf-8"))
    assert payload["python_executable"] == "C:/Python312/python.exe"
