import re
import sys

from hometax import conversion, login, runlog


def logs(tmp_path):
    return sorted((tmp_path / "logs").glob("*.log"))


def test_recording_tees_lines_with_time_and_keeps_screen_output(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runlog.checkpoint, "root", lambda: tmp_path)
    with runlog.recording("run") as path:
        print("STEP 로그인: 아이디 로그인")
        sys.stdout.write("끝줄 없음")
    assert capsys.readouterr().out == "STEP 로그인: 아이디 로그인\n끝줄 없음\n"
    text = path.read_text(encoding="utf-8")
    assert re.search(r"^\d\d:\d\d:\d\d 명령: run$", text, re.M)
    assert re.search(r"^\d\d:\d\d:\d\d STEP 로그인: 아이디 로그인$", text, re.M)
    assert re.search(r"^\d\d:\d\d:\d\d 끝줄 없음$", text, re.M)


def test_failure_writes_traceback_to_file_only_and_names_the_log(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runlog.checkpoint, "root", lambda: tmp_path)

    def stuck(*_):
        raise TimeoutError("양도소득세 파일변환신고 화면이 열리지 않았습니다.")

    monkeypatch.setattr(conversion, "login", lambda: "이미 로그인되어 있습니다.")
    monkeypatch.setattr(conversion, "validate", stuck)
    assert conversion.main(["prepare", "양도소득세", str(tmp_path / "x.01")]) == 1
    out = capsys.readouterr().out
    assert "Traceback" not in out
    assert out.splitlines()[-1] == "ERROR 양도소득세 파일변환신고 화면이 열리지 않았습니다."
    [path] = logs(tmp_path)
    assert f"실행 기록: {path}" in out
    text = path.read_text(encoding="utf-8")
    assert "Traceback" in text and "in stuck" in text
    assert sys.stdout is not None and not isinstance(sys.stdout, runlog._Tee)


def test_old_logs_are_pruned(monkeypatch, tmp_path):
    monkeypatch.setattr(runlog.checkpoint, "root", lambda: tmp_path)
    folder = tmp_path / "logs"
    folder.mkdir()
    for i in range(runlog.KEEP + 5):
        (folder / f"20260101-0000{i:02d}-run.log").write_text("", encoding="utf-8")
    with runlog.recording("run"):
        pass
    assert len(logs(tmp_path)) == runlog.KEEP


class Texts:
    def __init__(self, visible):
        self.visible = visible

    def filter(self, *, visible):
        assert visible is True
        return self

    def count(self):
        return int(self.visible)


class LoginScreen:
    def __init__(self, logout_after=None):
        self.polls, self.logout_after = 0, logout_after

    def get_by_text(self, text, exact):
        assert text == "로그아웃" and exact
        self.polls += 1
        return Texts(self.logout_after is not None and self.polls > self.logout_after)


def no_wait(monkeypatch, messages):
    clock = iter(range(0, 10_000))
    monkeypatch.setattr(login.time, "monotonic", lambda: next(clock) * 0.5)
    monkeypatch.setattr(login.time, "sleep", lambda _: None)
    monkeypatch.setattr(login, "_cert_password", lambda page: None)
    monkeypatch.setattr(login.popups, "handle", lambda *a, **k: [])
    monkeypatch.setattr(login.popups, "visible_messages", lambda page: messages(page))


def test_unknown_notice_stops_waiting_and_reports_its_text(monkeypatch):
    no_wait(monkeypatch, lambda page: ["비밀번호 변경 안내\n확인"])
    notices: list[str] = []
    assert login._wait_logged_in_or_cert(LoginScreen(), notices=notices) == "notice"
    assert notices == ["비밀번호 변경 안내\n확인"]
    assert "「비밀번호 변경 안내 확인」" in login._notice_message(notices)


def test_ruled_or_brief_notice_does_not_stop_login(monkeypatch):
    shown = iter([["세무대리인 전용 화면입니다"], ["잠깐 뜬 안내"], [], []] + [[]] * 50)
    no_wait(monkeypatch, lambda page: next(shown))
    assert login._wait_logged_in_or_cert(LoginScreen(logout_after=6)) == "in"


def test_visible_logout_counts_as_logged_in(monkeypatch):
    no_wait(monkeypatch, lambda page: [])
    assert login._wait_logged_in_or_cert(LoginScreen(logout_after=0)) == "in"


ROW = ("\n\n1\n\n상호(성명)\n\n가상고객\n\n사업자(주민) 등록번호\n\n000000-*******\n\n과세년월\n\n2026년1월\n\n"
       "신고구분\n\n예정(중간예납)\n\n신고서종류\n\n양도소득세 예정신고서\n\n신고유형\n\n정기신고\n\n접수여부\n\n"
       "미제출(2종)\n\n과세표준\n\n1,000,000\n\n실제납부할세액(본세)\n\n50,000\n\n1\n다음\n\n총1건\n")
HEADER = ("\n번호\n상호(성명)\n사업자(주민) 등록번호\n과세년월\n신고구분\n신고서종류\n신고유형\n접수여부\n"
          "과세표준\n실제납부할세액(본세)\n번호\n")


class Body:
    def __init__(self, text):
        self.text = text

    def locator(self, selector):
        assert selector == "body"
        return self

    def inner_text(self):
        return self.text


def test_pending_rows_read_wide_and_narrow_layouts():
    # 2026-10-27 실측 화면 문구의 구조(값은 가상): 넓은 창은 머리글 줄이 있고 좁은 창은 없다.
    lead = "[전자파일 제출하기] 버튼 누른 후 접수증을 꼭 확인하셔야 합니다."
    for text in (lead + HEADER + ROW, lead + ROW):
        [row] = conversion._pending_rows(Body(text))
        assert (row.name, row.period, row.form, row.status, row.tax_base, row.payable) == (
            "가상고객", "2026년1월", "양도소득세 예정신고서", "미제출(2종)", 1_000_000, 50_000)
        assert row.listed == 1 and row.id_front == "000000"
        assert "id_front" not in conversion._public(row) and "id_front" not in repr(row)


def test_a_row_that_cannot_be_read_does_not_borrow_the_next_rows_amounts():
    broken = ROW.replace("1,000,000", "확인중").replace("가상고객", "가상타인").replace("총1건", "")
    [row] = conversion._pending_rows(Body(HEADER + broken + ROW))
    assert row.name == "가상고객" and row.listed == 2
    [row] = conversion._pending_rows(Body(ROW.replace("총1건", "총12건").replace("1,000,000", "-1,000")))
    assert row.listed == 12 and row.tax_base == -1000
