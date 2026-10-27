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
