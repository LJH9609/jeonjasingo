import subprocess
import sys

import pytest

from wetax import conversion


@pytest.mark.parametrize("stdout,stderr,exit_code,expected", [
    ("", 'STEP 서식검증\nRESULT {"status":"validated"}\n', 0, 0),
    ('RESULT {"status":"validated"}\n', "", 0, 0),
    ("", "ERROR 서식검증 오류\n", 0, 1),
    ("", "", 0, 1),
    ("", 'RESULT {"status":"validated"}\n', 1, 1),
    ("", "Control of this task space is with the user\n", 0, 1),
])
def test_cli_reads_both_ego_output_channels_and_never_treats_silence_as_success(
    tmp_path, monkeypatch, capsys, stdout, stderr, exit_code, expected,
):
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **kwargs: None, raising=False)
    monkeypatch.setattr(conversion.ego, "command", lambda *args: ["fake-ego"])
    class FakePopen:  # 두 채널을 합쳐(stderr=STDOUT) 줄마다 읽는다
        def __init__(self, command, **kwargs):
            assert kwargs["stderr"] is subprocess.STDOUT
            self.stdout = iter((stdout + stderr).splitlines(keepends=True))

        def wait(self):
            return exit_code

    monkeypatch.setattr(conversion.subprocess, "Popen", FakePopen)
    assert conversion.main(["open", "--work-dir", str(tmp_path)]) == expected
    output = capsys.readouterr().out
    assert stdout in output and stderr in output
    if not stdout and not stderr:
        assert "ERROR" in output


def test_a_run_that_dies_without_a_word_is_reported_as_needs_check(tmp_path, monkeypatch, capsys):
    """Node가 까닭도 결과도 남기지 못하고 끊기면(강제 종료) 사용자가 이미 냈을 수 있다. 잠금 파일이 남은 것으로 안다."""
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **kwargs: None, raising=False)
    monkeypatch.setattr(conversion.ego, "command", lambda *args: ["fake-ego"])

    class FakePopen:
        def __init__(self, command, **kwargs):
            (tmp_path / "chrome-session.json.lock").write_text("")
            self.stdout = iter(["STEP 서식검증\n"])

        def wait(self):
            return 1

    monkeypatch.setattr(conversion.subprocess, "Popen", FakePopen)
    assert conversion.main(["open", "--browser", "chrome", "--work-dir", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "제출 여부를 모릅니다" in out and "잠금 파일이 남음" in out and conversion.NEEDS_CHECK in out


def test_each_browser_looks_at_the_other_browsers_history(tmp_path):
    for browser, other in (("chrome", "session.json"), ("ego", "chrome-session.json")):
        config = conversion.configuration("open", root=tmp_path, browser=browser)
        assert config["other_state_file"] == str(tmp_path / other)
