"""수임동의 신청: 입력 검사·결과 판정·이력·창. 가상 인물만 쓰고 홈택스에 접속하지 않는다."""
import contextlib
import io
import json
import os
import types

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from hometax import checkpoint, credentials, engagement as e
from submit_guard import certificate
from submit_ui import engagement as ui
from submit_ui.main_window import MainWindow
from submit_ui.qt_app import configure_application

NAME, RRN = "가상갑", "9001011234567"


def make_files(folder):
    files = {e.CUSTOMER_ID: folder / "id.jpg", e.CONSENT: folder / "consent.pdf", e.AGENT_ID: folder / "agent.png"}
    files[e.CUSTOMER_ID].write_bytes(b"\xff\xd8\xff" + b"1" * 20)
    files[e.CONSENT].write_bytes(b"%PDF-1.7 synthetic")
    files[e.AGENT_ID].write_bytes(b"\x89PNG\r\n\x1a\n" + b"2" * 20)
    return files


@pytest.fixture
def files(tmp_path):
    return make_files(tmp_path)


def raw(files, **more):
    return json.dumps({"name": NAME, "rrn": RRN, "files": {k: str(v) for k, v in files.items()}, **more}).encode()


# --- 로그인 전 입력 검사 ---

@pytest.mark.parametrize("slot, content, name, told", [
    (e.CUSTOMER_ID, None, None, "없습니다"),
    (e.CONSENT, b"", None, "비어"),
    (e.CONSENT, b"\xff\xd8\xff jpeg", None, "다릅니다"),
    (e.AGENT_ID, b"%PDF-1.7", None, "다릅니다"),
    (e.AGENT_ID, b"text", "agent.txt", "PDF·JPG·PNG"),
    (e.AGENT_ID, b"\xff\xd8\xff" + b"1" * 20, "copy.jpg", "같은 파일"),
])
def test_bad_files_stop_before_login(files, tmp_path, monkeypatch, capsys, slot, content, name, told):
    monkeypatch.setattr(e.c, "_login_or_raise", lambda: pytest.fail("로그인 전에 멈춰야 한다"))
    if content is None:
        files[slot].unlink()
    else:
        files[slot] = tmp_path / name if name else files[slot]
        files[slot].write_bytes(content)
    monkeypatch.setattr(e.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(raw(files))))
    assert e.main(["run"]) == 1
    out = capsys.readouterr().out
    assert told in out and slot in out


@pytest.mark.parametrize("rrn", ["", "900101-123456", "9013011234567", "9001019234567", "가나다"])
def test_bad_resident_number_is_not_echoed(rrn):
    with pytest.raises(ValueError) as told:
        e.check_person(NAME, rrn)
    assert not rrn or rrn not in str(told.value)


def test_resident_number_accepts_a_hyphen_and_never_shows_in_repr(files):
    assert e.check_person(" 가상갑 ", "900101-1234567") == (NAME, RRN)
    req = e.parse_request(raw(files))
    assert RRN not in repr(req) and str(files[e.CONSENT]) not in repr(req)
    assert "1234567" not in credentials.mask_text("fill('1234567') 900101 900101-1234567")
    assert "900101" not in credentials.mask_text("fill('1234567') 900101 900101-1234567")


def test_command_takes_no_personal_data_as_arguments(capsys):
    assert e.main(["run", NAME, RRN]) == 2


# --- 결과 판정 ---

@pytest.mark.parametrize("text, result, outcome, existing", [
    ("수임납세자 등록이 완료되었습니다.", "S", e.ACCEPTED, False),
    ("타소득 포함으로 수임 처리된 내역이 있습니다.", "S", e.ACCEPTED, True),
    ("다른 세무대리인에게 수임되어 있습니다.", "F", e.REJECTED, False),
    ("유효 자료가 없음", "F", e.REJECTED, False),
    ("처음 보는 거절", "F", e.REJECTED, False),
    ("처음 보는 글", "S", e.UNKNOWN, False),
    ("등록하시겠습니까?", "", e.UNKNOWN, False),
    ("", "", e.UNKNOWN, False),
])
def test_register_answers(text, result, outcome, existing):
    answer = e.judge_register(text, result)
    assert (answer.outcome, answer.existing) == (outcome, existing)


@pytest.mark.parametrize("text, result, code, outcome, existing", [
    ("", "S", "", e.ACCEPTED, False),
    ("신청이 완료되었습니다.", "", "", e.ACCEPTED, False),
    ("신청서가 접수되었습니다.", "", "", e.ACCEPTED, False),
    ("신청하시겠습니까?", "", "", e.UNKNOWN, False),
    ("접수되지 않았습니다.", "", "", e.REJECTED, False),
    ("접수되지 않았습니다.", "S", "", e.UNKNOWN, False),
    ("서류를 확인하세요", "F", "", e.REJECTED, False),
    ("", "F", e.EXISTING_CODE, e.REJECTED, True),
    ("기존 세무대리인 수임이 있습니다", "F", "", e.REJECTED, True),
])
def test_apply_answers(text, result, code, outcome, existing):
    answer = e.judge_apply(text, result, code)
    assert (answer.outcome, answer.existing) == (outcome, existing)


@pytest.mark.parametrize("body", ["", "<html>", "[]", '{"resultMsg": null}', '{"resultMsg": {}}'])
def test_unreadable_reply_is_unknown(body):
    assert e.judge_reply(body, e.judge_apply).outcome == e.UNKNOWN


# --- 두 단계와 이력 ---

@pytest.fixture
def flow(files, monkeypatch):
    """화면 단계(_register·_apply)를 답 목록으로 바꾼 흐름. calls에 연 단계가 남는다."""
    monkeypatch.setattr(checkpoint, "locked", contextlib.nullcontext)  # 잠금은 Windows 전용(msvcrt)
    monkeypatch.setattr(e.c, "_login_or_raise", lambda: None)
    monkeypatch.setattr(certificate, "confirm_before_submit", lambda site: "확인함")
    state = types.SimpleNamespace(calls=[], register=e.Answer(e.ACCEPTED), apply=e.Answer(e.ACCEPTED))

    def step(name, status):
        def run(req, history, form=""):
            state.calls.append(form or name)
            history.put(status, existing=form == e.REPLACE)
            answer = getattr(state, name)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return run
    monkeypatch.setattr(e, "_register", step("register", e.REGISTERING))
    monkeypatch.setattr(e, "_apply", step("apply", e.APPLYING))
    state.run = lambda **more: e.engage(e.parse_request(raw(files, **more)))
    return state


def test_accepted_application_is_not_reported_as_customer_consent(flow):
    result = flow.run()
    assert result["status"] == e.ACCEPTED and "동의가 끝났다는 뜻이 아닙니다" in result["message"]
    assert flow.calls == ["register", e.NEW]
    with pytest.raises(RuntimeError, match="이미 접수"):
        flow.run()
    assert len(flow.calls) == 2


def test_store_keeps_the_agent_id_path_but_no_resident_number(flow, files):
    flow.run()
    text = (checkpoint.root() / "engagement.json").read_text(encoding="utf-8")
    assert "1234567" not in text and "900101" not in text
    assert e.remembered_agent_id() == str(files[e.AGENT_ID])


@pytest.mark.parametrize("stage, after", [("register", ["register", e.NEW]), ("apply", [e.NEW])])
def test_unknown_result_blocks_until_the_user_releases_it(flow, files, stage, after):
    setattr(flow, stage, e.Answer(e.UNKNOWN))
    first = flow.run()
    assert first["status"] == e.UNKNOWN and "다시 신청하지 말고" in first["message"]
    done = len(flow.calls)
    files[e.CONSENT].write_bytes(b"%PDF-1.7 scanned again")  # 다시 스캔해도 같은 성명이면 막는다
    again = flow.run()
    assert again["status"] == e.UNKNOWN and again["key"] == first["key"] and len(flow.calls) == done
    files[e.CONSENT].write_bytes(b"%PDF-1.7 synthetic")
    e.settle(first["key"], accepted=False)
    setattr(flow, stage, e.Answer(e.ACCEPTED))
    assert flow.run()["status"] == e.ACCEPTED
    assert flow.calls[done:] == after
    with pytest.raises(RuntimeError, match="풀 것이 없습니다"):
        e.settle(first["key"], accepted=False)


@pytest.mark.parametrize("where", ["register", "apply"])
def test_existing_engagement_needs_the_users_choice(flow, where):
    if where == "register":
        flow.register = e.Answer(e.ACCEPTED, existing=True)
    else:
        flow.apply = e.Answer(e.REJECTED, existing=True)
    result = flow.run()
    assert result["status"] == e.CHOICE and "해지될 수 있습니다" in result["message"]
    assert e.REPLACE not in flow.calls
    before = len(flow.calls)
    assert flow.run()["status"] == e.CHOICE and len(flow.calls) == before  # 다시 눌러도 스스로 고르지 않는다
    flow.apply = e.Answer(e.ACCEPTED)
    assert flow.run(replace=True)["status"] == e.ACCEPTED
    assert flow.calls[before:] == [e.REPLACE]


def test_replace_form_is_refused_without_a_recorded_existing_engagement(flow):
    with pytest.raises(RuntimeError, match="해지 후 등록"):
        flow.run(replace=True)
    assert flow.calls == []


def test_not_pressed_and_rejected_can_start_again(flow):
    flow.register = e.NotPressed("취소")
    with pytest.raises(e.NotPressed):
        flow.run()
    flow.register = e.Answer(e.REJECTED, "맞지 않습니다")
    assert flow.run()["status"] == e.REJECTED
    flow.register = e.Answer(e.ACCEPTED)
    flow.apply = e.NotPressed("취소")
    with pytest.raises(e.NotPressed):
        flow.run()
    flow.apply = e.Answer(e.REJECTED, "서류")
    assert flow.run()["status"] == e.REJECTED
    assert flow.calls == ["register", "register", "register", e.NEW, e.NEW]  # 등록 요청은 다시 하지 않는다


def test_registered_by_hand_starts_from_the_form(flow):
    assert flow.run(registered=True)["status"] == e.ACCEPTED
    assert flow.calls == [e.NEW]


# --- 창 ---

@pytest.fixture
def dialog(files, monkeypatch):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    window = ui.EngagementDialog()
    window.name.setText(NAME)
    window.rrn.setText("900101-1234567")
    for slot, path in files.items():
        window.paths[slot].setText(str(path))
    window.runs = []
    monkeypatch.setattr(window, "run", lambda step, args, payload=b"": window.runs.append((args, payload)))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("묻지 않아야 함"))
    yield window
    window.deleteLater()


def finish(window, **result):
    window.output = "RESULT " + json.dumps(result, ensure_ascii=False)
    window.process_finished(0, None)


def test_dialog_passes_the_resident_number_only_through_stdin(dialog, files):
    dialog.start_button.click()
    (args, payload), = dialog.runs
    assert args == ["run"]
    req = e.parse_request(payload)
    assert (req.name, req.rrn, req.files, req.registered, req.replace) == (NAME, RRN, files, False, False)
    assert RRN not in dialog.log.toPlainText()


def test_dialog_checks_files_before_running(dialog, files, monkeypatch):
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: told.append(a[2]))
    files[e.CONSENT].write_bytes(b"")
    dialog.start_button.click()
    assert dialog.runs == [] and "비어" in told[0]


def test_dialog_separates_accepted_from_consent_and_clears_the_number(dialog):
    finish(dialog, status=e.ACCEPTED, stage="신청서", message=e.CONSENT_TEXT, key="")
    assert "접수됨(고객 동의는 미확인)" in dialog.summary.text()
    assert dialog.rrn.text() == ""


@pytest.mark.parametrize("answer, runs", [("No", 0), ("Yes", 1)])
def test_dialog_asks_before_replacing(dialog, monkeypatch, answer, runs):
    asked = []

    def question(_parent, _title, text, _buttons, default):
        asked.append(text)
        assert default == QMessageBox.StandardButton.No
        return QMessageBox.StandardButton[answer]
    monkeypatch.setattr(QMessageBox, "question", question)
    finish(dialog, status=e.CHOICE, stage="신청서", message=e.REPLACE_TEXT, key="")
    assert "해지될 수 있습니다" in asked[0] and len(dialog.runs) == runs
    if runs:
        assert json.loads(dialog.runs[0][1])["replace"] is True


def test_dialog_cancel_is_graceful_only_while_waiting_for_the_user(dialog, tmp_path, monkeypatch):
    killed = []
    dialog.process = types.SimpleNamespace(state=lambda: ui.QProcess.ProcessState.Running, kill=lambda: killed.append(1))
    monkeypatch.setattr(ui.QTimer, "singleShot", lambda *a: None)
    dialog.cancel_file = str(tmp_path / "cancel")
    dialog.output = f"STEP 신청서 화면\n{e.USER_STEP}: 누르세요\n"
    dialog.cancel()
    assert os.path.exists(dialog.cancel_file) and not killed
    dialog.output += "STEP 서류 첨부\n"
    dialog.cancel()
    assert killed
    dialog.output = f"{e.USER_STEP}: 누르세요\n"  # 강제로 끝났으면 신청하지 않았다고 말하지 않는다
    dialog.process = None
    dialog.process_finished(1, None)
    assert "신청 여부를 모릅니다" in dialog.summary.text()


def test_main_window_opens_the_dialog_once_and_closing_clears_the_number(files):
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    window = MainWindow()
    opened = window.open("engagement")
    opened.rrn.setText(RRN)
    assert window.open("engagement") is opened
    opened.reject()
    assert opened.rrn.text() == ""
    window.close()


# --- PR 16 검토 반영 ---

def customer_fields(window):
    return [window.name.text(), window.rrn.text(), window.paths[e.CUSTOMER_ID].text(), window.paths[e.CONSENT].text()]


@pytest.mark.parametrize("end", ["accepted", "close"])
def test_customer_fields_are_emptied_so_papers_never_reach_the_next_customer(dialog, files, end):
    dialog.registered.setChecked(True)
    if end == "accepted":
        finish(dialog, status=e.ACCEPTED, stage="신청서", message=e.CONSENT_TEXT, key="")
    else:
        dialog.reject()
    assert customer_fields(dialog) == ["", "", "", ""] and not dialog.registered.isChecked()
    assert dialog.paths[e.AGENT_ID].text() == str(files[e.AGENT_ID])


@pytest.mark.parametrize("status", [e.REJECTED, e.UNKNOWN, e.CHOICE])
def test_customer_fields_stay_when_the_user_has_to_continue(dialog, monkeypatch, status):
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.No)
    before = customer_fields(dialog)
    finish(dialog, status=status, stage="신청서", message="", key="")
    assert customer_fields(dialog) == before and all(before)


@pytest.mark.parametrize("stage, status, calls", [
    ("register", e.REGISTERED, ["register", e.NEW]),  # 등록 요청이 접수된 것이면 신청서부터
    ("apply", e.DONE, ["register", e.NEW]),
])
def test_user_can_record_that_an_unknown_one_was_accepted(flow, stage, status, calls):
    setattr(flow, stage, e.Answer(e.UNKNOWN))
    key = flow.run()["key"]
    result = e.settle(key, accepted=True)
    assert e.read_store()["history"][key]["status"] == status and result["done"] is (stage == "apply")
    if stage == "apply":
        with pytest.raises(RuntimeError, match="이미 접수"):
            flow.run()
    else:
        assert flow.run()["status"] == e.ACCEPTED
    assert flow.calls == calls


def test_unknown_result_tells_when_and_whether_it_is_another_consent_form(flow, files):
    flow.apply = e.Answer(e.UNKNOWN)
    first = flow.run()
    assert first["own"] is True and first["at"] == e.read_store()["history"][first["key"]]["at"]
    files[e.CONSENT].write_bytes(b"%PDF-1.7 same name, another person")
    other = flow.run()
    assert other["own"] is False and other["at"] == first["at"] and "같은 성명" in other["message"]


@pytest.mark.parametrize("own, shown", [(True, "이 수임동의서로 낸 신청"), (False, "같은 성명의 앞선 신청")])
@pytest.mark.parametrize("command", ["", "release", "accepted"])
def test_dialog_shows_which_application_it_asks_about(dialog, monkeypatch, own, shown, command):
    asked = []
    monkeypatch.setattr(dialog, "choose_settle", lambda text: asked.append(text) or command)
    finish(dialog, status=e.UNKNOWN, stage="신청서", message="", key="abc", at="2026-12-23 10:20:30", own=own)
    assert shown in asked[0] and "2026-12-23 10:20:30" in asked[0]
    assert dialog.runs == ([([command, "abc"], b"")] if command else [])
    finish(dialog, status="settled", done=command == "accepted", message="적었습니다")
    assert (customer_fields(dialog) == ["", "", "", ""]) is (own and command == "accepted")


def test_settle_question_changes_nothing_by_default(dialog):
    box, commands = dialog.settle_box("시험")
    assert sorted(commands.values()) == ["accepted", "release"]
    assert box.defaultButton() not in commands and box.escapeButton() is box.defaultButton()
    box.deleteLater()


def test_only_menu_codes_are_taken_from_the_address():
    url = f"https://hometax.go.kr/w.html?w2xPath=/ui&tmIdx=06&tm2lIdx=0612000000&tm3lIdx=0612345678&resno={RRN}&nm=%EA%B0%80"
    assert e._menu_codes(url) == "tmIdx=06 tm2lIdx=0612000000 tm3lIdx=0612345678"
    assert e._menu_codes(f"https://hometax.go.kr/w.html?tm3lIdx={RRN}") == "없음"
