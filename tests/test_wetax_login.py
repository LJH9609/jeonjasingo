import base64
import json

import pytest

from wetax import login


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'cp949'])
def test_import_named_credentials_preserves_source_and_encrypts(tmp_path, monkeypatch, encoding):
    source = tmp_path / 'input.txt'
    source.write_text('인증서이름: 가상인증서\n비밀번호: synthetic-password\n', encoding=encoding)
    original = source.read_bytes()
    monkeypatch.setattr(login, 'STORE', tmp_path / 'encrypted.json')
    monkeypatch.setattr(login, '_protect', lambda value: 'dpapi:' + base64.b64encode(value.encode()).decode())
    monkeypatch.setattr(login, '_unprotect', lambda value: base64.b64decode(value[6:]).decode())
    login.save_from_file(source)
    assert source.read_bytes() == original
    assert login.load().certificate_name == '가상인증서'
    assert login.load().password == 'synthetic-password'
    assert 'synthetic-password' not in login.STORE.read_text()


def test_incomplete_named_file_does_not_replace_settings(tmp_path, monkeypatch):
    source = tmp_path / 'input.txt'
    source.write_text('인증서이름: 가상인증서\n다른항목: unknown\n', encoding='utf-8')
    monkeypatch.setattr(login, 'STORE', tmp_path / 'encrypted.json')
    login.STORE.write_text('existing encrypted settings')
    with pytest.raises(ValueError):
        login.save_from_file(source)
    assert login.STORE.read_text() == 'existing encrypted settings'


def test_settings_are_encrypted_and_password_is_omitted_from_representation(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "STORE", tmp_path / "credentials.json")
    monkeypatch.setattr(login, "_protect", lambda value: "dpapi:" + base64.b64encode(value.encode()).decode())
    monkeypatch.setattr(login, "_unprotect", lambda value: base64.b64decode(value[6:]).decode())
    login.save("가상인증서", "synthetic-secret")
    assert "synthetic-secret" not in login.STORE.read_text(encoding="utf-8")
    secret = login.load()
    assert secret.certificate_name == "가상인증서" and secret.password == "synthetic-secret"
    assert "synthetic-secret" not in repr(secret)


def test_no_password_does_not_write_any_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "STORE", tmp_path / "credentials.json")
    with pytest.raises(ValueError):
        login.save("", "")
    assert not login.STORE.exists()


def test_missing_settings_has_a_setup_message(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "STORE", tmp_path / "missing.json")
    with pytest.raises(RuntimeError, match="자동 로그인 설정"):
        login.load()


class Element:
    def __init__(self, count=1, events=None):
        self.n = count
        self.events = events if events is not None else []

    def count(self):
        return self.n

    def filter(self, **kwargs):
        return self

    @property
    def first(self):
        return self

    def click(self):
        self.events.append("click")

    def press_sequentially(self, value, **kwargs):
        self.events.append("typed")


def test_ambiguous_certificate_is_rejected_before_password_entry():
    class Frame:
        def locator(self, selector):
            assert "#grid" in selector
            return Element(2)

    with pytest.raises(RuntimeError, match="한 개로 식별"):
        login.enter_certificate(Frame(), login.LoginSecret("", "synthetic-secret"))


def test_certificate_password_is_typed_once_through_normal_controls():
    events = []

    class Frame:
        def locator(self, selector):
            return Element(events=events)

    login.enter_certificate(Frame(), login.LoginSecret("가상인증서", "synthetic-secret"))
    assert events == ["click", "click", "typed", "click"]


def test_existing_login_does_not_touch_certificate_or_credentials(monkeypatch):
    monkeypatch.setattr(login, "is_logged_in", lambda page: True)
    login.login_page(object(), login.LoginSecret("", "synthetic-secret"))


def test_certificate_alert_stops_without_retry(monkeypatch):
    from wetax import native_login
    monkeypatch.setattr(native_login, "find_window", lambda: None)
    state = {"handler": None}
    entries = []

    class Screen:
        def goto(self, url):
            pass

        def on(self, name, handler):
            state["handler"] = handler

        def remove_listener(self, *args):
            pass

        def locator(self, selector):
            return Element()

    class Dialog:
        def dismiss(self):
            entries.append("dismiss")

    def enter(frame, secret):
        entries.append("enter")
        state["handler"](Dialog())

    monkeypatch.setattr(login, "is_logged_in", lambda page: False)
    monkeypatch.setattr(login, "_cert_frame", lambda page: object())
    monkeypatch.setattr(login, "enter_certificate", enter)
    monkeypatch.setattr(login.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="재시도하지 않습니다"):
        login.login_page(Screen(), login.LoginSecret("", "synthetic-secret"))
    assert entries == ["enter", "dismiss"]


def test_save_cli_never_echoes_a_secret_on_failure(monkeypatch, capsys):
    import io
    import sys

    secret = "synthetic-secret-do-not-echo"
    monkeypatch.setattr(sys.stdin, "read", lambda *args: json.dumps({"password": secret}))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"password": secret})))
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **kwargs: None, raising=False)
    monkeypatch.setattr(login, "save", lambda *args: (_ for _ in ()).throw(RuntimeError(secret)))
    assert login.main(["save-stdin"]) == 1
    assert secret not in capsys.readouterr().out


def test_classify_dialog_distinguishes_install_rejection_and_notice():
    assert login.classify_dialog("안전한 홈페이지 사용을 위해 인증서 프로그램 설치페이지로 이동합니다.") == "install"
    assert login.classify_dialog("보안프로그램 설치가 필요합니다.") == "install"
    assert login.classify_dialog("인증서 비밀번호가 틀렸습니다. (1/5회)") == "rejected"
    assert login.classify_dialog("비밀번호 오류입니다.") == "rejected"
    assert login.classify_dialog("비밀번호 오류 시 인증서가 잠깁니다.") == "notice"
    assert login.classify_dialog("키보드보안 프로그램 미사용으로 진행합니다.") == "notice"


def test_install_dialog_is_dismissed_and_stops_without_locking_vault(monkeypatch):
    from wetax import native_login

    monkeypatch.setattr(native_login, "find_window", lambda: None)
    state = {"handler": None}
    actions = []
    reported = []

    class Screen:
        def goto(self, url):
            pass

        def on(self, name, handler):
            state["handler"] = handler

        def remove_listener(self, *args):
            pass

        def locator(self, selector):
            class Btn(Element):
                def click(self):
                    state["handler"](InstallDialog())

            return Btn()

    class InstallDialog:
        message = "안전한 홈페이지 사용을 위해 인증서 프로그램 설치페이지로 이동합니다."

        def accept(self):
            actions.append("accept")

        def dismiss(self):
            actions.append("dismiss")

    monkeypatch.setattr(login, "is_logged_in", lambda page: False)
    monkeypatch.setattr(login, "_cert_frame", lambda page: None)
    monkeypatch.setattr(login, "report_login", lambda **kw: reported.append(kw))
    monkeypatch.setattr(login.time, "sleep", lambda seconds: None)

    with pytest.raises(login.InstallDialogError, match="설치 안내"):
        login.login_page(Screen(), login.LoginSecret("", "synthetic-secret"), timeout=1)
    assert actions == ["dismiss"]
    assert reported == []


def test_general_notice_dialog_before_sign_is_accepted_and_login_succeeds(monkeypatch):
    from wetax import native_login

    state = {"handler": None, "logged_in": False}
    actions = []
    reported = []

    class Screen:
        def goto(self, url):
            pass

        def on(self, name, handler):
            state["handler"] = handler

        def remove_listener(self, *args):
            pass

        def locator(self, selector):
            class Btn(Element):
                def click(self):
                    state["handler"](NoticeDialog())

            return Btn()

    class NoticeDialog:
        message = "키보드보안 미사용 안내입니다."

        def accept(self):
            actions.append("accept")

        def dismiss(self):
            actions.append("dismiss")

    def fake_enter(hwnd, secret):
        actions.append("enter")
        state["logged_in"] = True
        return {"hwnd": hwnd, "pid": 1, "pre_hwnds": {hwnd}, "pre_texts": set()}

    monkeypatch.setattr(native_login, "find_window", lambda: 100)
    monkeypatch.setattr(native_login, "enter", fake_enter)
    monkeypatch.setattr(native_login, "find_rejection_window", lambda *a: None)
    monkeypatch.setattr(login, "is_logged_in", lambda page: state["logged_in"])
    monkeypatch.setattr(login, "_cert_frame", lambda page: None)
    monkeypatch.setattr(login, "report_login", lambda **kw: reported.append(kw))
    monkeypatch.setattr(login.time, "sleep", lambda seconds: None)

    login.login_page(Screen(), login.LoginSecret("가상인증서", "synthetic-secret"), timeout=2)
    assert actions == ["accept", "enter"]
    assert reported == [{"ok": True, "vault": None}]


def test_native_sign_protocol_reports_ok_and_blocks_on_native_rejection(monkeypatch):
    import io
    from wetax import native_login

    reported = []
    monkeypatch.setattr(native_login, "ensure_available", lambda: None)
    monkeypatch.setattr(native_login, "find_window", lambda: 555)
    monkeypatch.setattr(native_login, "enter", lambda hwnd, secret: {"hwnd": hwnd, "pid": 99, "pre_hwnds": {hwnd}, "pre_texts": set()})
    monkeypatch.setattr(native_login, "find_rejection_window", lambda baseline, fn: None)
    monkeypatch.setattr(login, "report_login", lambda **kw: reported.append(kw))

    out = io.StringIO()
    rc = login.run_native_sign(
        login.LoginSecret("가상인증서", "synthetic-secret"),
        timeout=1.0,
        watch_timeout=2.0,
        stdin=io.StringIO("SIGN\nOK\n"),
        stdout=out,
        poll_interval=0.01,
    )
    assert rc == login.EXIT_OK
    lines = out.getvalue().splitlines()
    assert "READY" in lines and "SIGNED" in lines
    assert any(line.startswith("RESULT ") for line in lines)
    assert reported == [{"ok": True, "vault": None}]
    assert "synthetic-secret" not in out.getvalue()

    # 네이티브 거절 팝업 감지 시 auth_rejected 보고 + AuthRejectedError
    reported.clear()
    monkeypatch.setattr(native_login, "find_rejection_window", lambda baseline, fn: "비밀번호가 틀렸습니다.")
    out2 = io.StringIO()

    def _open_pipe():
        yield "SIGN\n"
        import threading

        threading.Event().wait(1.0)

    with pytest.raises(login.AuthRejectedError, match="재시도하지 않습니다"):
        login.run_native_sign(
            login.LoginSecret("가상인증서", "synthetic-secret"),
            timeout=1.0,
            watch_timeout=2.0,
            stdin=_open_pipe(),
            stdout=out2,
            poll_interval=0.01,
        )
    assert reported == [{"ok": False, "reason": "auth_rejected", "vault": None}]


def test_cli_login_uses_persistent_context_and_surfaces_uia_zero_guidance(monkeypatch, capsys):
    import sys
    from contextlib import contextmanager
    from wetax import native_login

    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **kwargs: None, raising=False)
    monkeypatch.setattr(login.wetax_browser, "reexec_if_needed", lambda *a, **kw: None)
    monkeypatch.setattr(login, "load", lambda: login.LoginSecret("가상인증서", "synthetic-secret"))

    opened = []

    @contextmanager
    def fake_wetax_page():
        opened.append(True)
        yield object()

    monkeypatch.setattr(login.wetax_browser, "wetax_page", fake_wetax_page)
    monkeypatch.setattr(login, "is_logged_in", lambda page: False)
    monkeypatch.setattr(
        login,
        "login_page",
        lambda page, secret: (_ for _ in ()).throw(native_login.CertDialogAccessError(native_login.UIA_EMPTY_MESSAGE)),
    )

    rc = login.main(["login"])
    assert rc == login.EXIT_ERROR
    assert opened == [True]
    out = capsys.readouterr().out
    assert "CrossEX Live Checker" in out
    assert "synthetic-secret" not in out
