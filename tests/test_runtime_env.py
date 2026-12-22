"""브라우저 조작용 전용 환경(.venv) 찾기·점검: 없거나 맞지 않으면 시작 전에 멈추고, 기본 파이썬으로 넘어가지 않는다."""
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

import runtime_env
from submit_ui import batch as ui_batch
from submit_ui import hometax as ui_hometax
from submit_ui import wetax as ui_wetax
from submit_ui.qt_app import configure_application
from wetax import browser as wetax_browser

ROOT = Path(__file__).resolve().parents[1]
ENTRY_MODULES = ["hometax.login", "hometax.conversion", "hometax.batch", "hometax.attach", "hometax.split",
                 "wetax.conversion", "wetax.login", "wetax.slip"]


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    configure_application(instance)
    return instance


@pytest.fixture
def env(tmp_path, monkeypatch):
    """가상 전용 환경: python.exe 자리와 요구 목록을 임시 폴더에 둔다. 점검 결과는 시험이 정한다."""
    python = tmp_path / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    monkeypatch.setattr(runtime_env, "ENV_DIR", tmp_path / ".venv")
    monkeypatch.setattr(runtime_env, "PYTHON", python)
    monkeypatch.setattr(runtime_env, "_checked", [])
    monkeypatch.setattr(runtime_env, "_problems_of_env", lambda: [])
    return python


def test_requirements_are_read_from_the_browser_list_and_compared_by_exact_version(tmp_path):
    wanted = tmp_path / "requirements-browser.txt"
    wanted.write_text(f"# 설명\npytest=={metadata.version('pytest')}  # 꼬리 설명\n\nPySide6==0.0.1\n가상-없는-패키지==1.0\n",
                      encoding="utf-8")
    assert runtime_env.required(wanted)[0] == ("pytest", metadata.version("pytest"))
    found = runtime_env.problems(wanted)
    assert len(found) == 2
    assert found[0].startswith("PySide6 ") and "필요 0.0.1" in found[0]
    assert found[1] == "가상-없는-패키지 없음(필요 1.0)"
    names = [name for name, version in runtime_env.required() if version]
    assert {"playwright", "pywin32", "pywinauto", "pypdf", "pymupdf"} <= set(names)  # 실제 목록은 모두 판을 고정한다


def test_missing_environment_stops_with_what_to_run(env):
    env.unlink()
    with pytest.raises(runtime_env.EnvError) as caught:
        runtime_env.browser_python()
    assert "전용 환경(.venv)이 없습니다" in str(caught.value) and "setup.ps1" in str(caught.value)


def test_wrong_packages_stop_with_their_names_and_are_checked_again_next_time(env, monkeypatch):
    monkeypatch.setattr(runtime_env, "_problems_of_env", lambda: ["playwright 1.60.0(필요 1.66.0)", "pywin32 없음(필요 312)"])
    with pytest.raises(runtime_env.EnvError) as caught:
        runtime_env.browser_python()
    text = str(caught.value)
    assert "playwright 1.60.0(필요 1.66.0)" in text and "pywin32 없음" in text and "setup.ps1" in text
    monkeypatch.setattr(runtime_env, "_problems_of_env", lambda: [])  # setup.ps1을 돌린 뒤
    assert runtime_env.browser_python() == str(env)


def test_command_from_another_python_runs_once_in_the_environment(env, monkeypatch):
    ran = []
    monkeypatch.setattr(runtime_env, "in_env", lambda: False)
    monkeypatch.delenv(runtime_env._GUARD_ENV, raising=False)
    monkeypatch.setattr(runtime_env.subprocess, "run",
                        lambda command, **kwargs: ran.append((command, kwargs)) or subprocess.CompletedProcess(command, 7))
    assert runtime_env.run_in_env("hometax.login", ["login"]) == 7
    assert ran[0][0] == [str(env), "-u", "-m", "hometax.login", "login"]
    assert ran[0][1]["env"][runtime_env._GUARD_ENV] == "1"
    monkeypatch.setenv(runtime_env._GUARD_ENV, "1")  # 다시 실행된 쪽은 또 넘기지 않는다
    assert runtime_env.run_in_env("hometax.login", ["login"]) is None and len(ran) == 1


def test_command_inside_the_environment_just_continues(env, monkeypatch):
    monkeypatch.setattr(runtime_env, "in_env", lambda: True)
    monkeypatch.setattr(runtime_env.subprocess, "run", lambda *args, **kwargs: pytest.fail("다시 실행하면 안 된다"))
    assert runtime_env.run_in_env("hometax.conversion", ["run"]) is None


def test_command_stops_before_anything_when_the_environment_is_wrong(env, monkeypatch, capsys):
    monkeypatch.setattr(runtime_env, "in_env", lambda: False)
    monkeypatch.setattr(runtime_env, "_problems_of_env", lambda: ["pywinauto 없음(필요 0.6.9)"])
    monkeypatch.setattr(runtime_env.subprocess, "run", lambda *args, **kwargs: pytest.fail("아무것도 실행하면 안 된다"))
    assert runtime_env.run_in_env("wetax.conversion", ["run", "a.Y13"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("ERROR ") and "pywinauto 없음" in out and "setup.ps1" in out


@pytest.mark.parametrize("module", ENTRY_MODULES)
def test_every_command_entry_goes_through_the_environment_check(module):
    source = (ROOT / (module.replace(".", "/") + ".py")).read_text(encoding="utf-8")
    assert f'runtime_env.run_in_env("{module}", sys.argv[1:])' in source.split('if __name__ == "__main__":')[1]


def test_window_commands_use_the_environment_python_and_never_the_py_launcher(env):
    assert ui_hometax.python_command() == [str(env), "-u"]
    assert wetax_browser._python_candidates() == [[str(env)]]
    env.unlink()
    assert wetax_browser._python_candidates() == []


@pytest.mark.parametrize("kind", ["hometax", "wetax", "batch"])
def test_windows_do_not_start_a_filing_when_the_environment_is_wrong(app, env, monkeypatch, tmp_path, kind):
    """전용 환경이 맞지 않으면 알리고 끝: 프로세스도, 저장 폴더도, 기록도 만들지 않는다."""
    monkeypatch.setattr(runtime_env, "_problems_of_env", lambda: ["playwright 없음(필요 1.66.0)"])
    told = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: told.append(text))
    filing = tmp_path / ("a.Y13" if kind == "wetax" else "a.01")
    filing.write_bytes(b"")
    out = tmp_path / "out"
    if kind == "batch":
        dialog = ui_batch.BatchDialog()
        monkeypatch.setattr(dialog, "problems", lambda check=False: [])
        monkeypatch.setattr(dialog, "launch", lambda *args: pytest.fail("시작하면 안 된다"))
        dialog.out_dir.setText(str(out))
        dialog.start()
    elif kind == "wetax":
        dialog = ui_wetax.WetaxDialog()
        monkeypatch.setattr(ui_wetax, "command", lambda *args: pytest.fail("시작하면 안 된다"))
        dialog.path.setText(str(filing))
        dialog.launch("run")
    else:
        dialog = ui_hometax.HometaxDialog("양도소득세")
        dialog.path.setText(str(filing))
        dialog.out_dir.setText(str(out))
        dialog.start()
    assert len(told) == 1 and "playwright 없음" in told[0] and "setup.ps1" in told[0]
    assert getattr(dialog, "process", None) is None and not out.exists()
    assert "▶" not in dialog.log.toPlainText()
    dialog.close()


@pytest.mark.skipif(sys.platform != "win32" or not runtime_env.in_env(), reason="이 저장소의 .venv에서 돌 때만 실제 환경을 본다")
def test_this_environment_has_everything_the_browser_work_needs():
    assert runtime_env.problems() == []
