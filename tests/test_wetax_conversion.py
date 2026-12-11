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
