"""공통 로그인 금고(`jhvault`) 연결 종합 시험.

이중 읽기, 3단계 인증서 비밀번호 우선순위, 출처별 잠금(auth_rejected) 연동,
종료 코드 3(NEED_LOGIN)/4(AUTH_BLOCKED), 호환 사본 및 소유권 보호, UI 카드 팝업,
복호화 0회 상태 조회, 비밀 원문 로그 유출 0건을 검증한다.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from hometax import conversion as hometax_conversion
from hometax import credentials as hometax_credentials
from hometax import login as hometax_login
from hometax import runlog as hometax_runlog
from submit_ui import hometax as ui_hometax
from submit_ui import vault_ui
from submit_ui import wetax as ui_wetax
from submit_ui.qt_app import configure_application
from wetax import login as wetax_login
from wetax import native_login
from tests.conftest import FakeDpapiBackend, _INITIAL_LOCALAPPDATA_ROOT, assert_not_real_protected_path


# ---------------------------------------------------------------------------
# 플랫폼 무관(Linux CI 포함) 인메모리 StubVault (jhvault 공개 계약 1:1 구현)
# ---------------------------------------------------------------------------

class _StubNotRegistered(Exception):
    pass


class _StubAuthBlocked(Exception):
    def __init__(self, item_ref: str) -> None:
        self.item_ref = item_ref
        super().__init__(f"{item_ref} 잠김")


_StubNotRegistered.__name__ = "NotRegisteredError"
_StubAuthBlocked.__name__ = "AuthBlockedError"


@dataclass(frozen=True)
class _StubStatus:
    service: str
    registered: bool = False
    corrupted: bool = False
    display_hint: str = ""
    fields: tuple[str, ...] = ()
    auth_blocked: bool = False


class _StubItem:
    def __init__(self, service: str, values: dict[str, Any]) -> None:
        self.item_ref = service
        self._values = dict(values)

    def text(self, name: str, default: str | None = None) -> str:
        if name not in self._values:
            if default is not None:
                return default
            raise KeyError(name)
        return str(self._values[name])

    def secret(self, name: str) -> Any:
        return hometax_credentials._FallbackSecret(self._values[name])

    def secret_or_none(self, name: str) -> Any:
        if name not in self._values or not self._values[name]:
            return None
        return hometax_credentials._FallbackSecret(self._values[name])


class StubVault:
    """Linux CI 등 외부 `로그인금고` 저장소가 없는 환경에서도 동일 계약을 검증하는 대역 금고."""

    def __init__(self, vault_dir: Path) -> None:
        self.vault_dir = vault_dir
        self._items: dict[str, dict[str, Any]] = {}
        self._blocked: set[str] = set()
        self.reports: list[tuple[str, bool, str, str]] = []
        self.decrypt_count = 0

    def available(self) -> bool:
        return True

    def save(self, item_ref: str, values: dict[str, Any], *, consumer: str) -> None:
        self._items[item_ref] = dict(values)
        self._blocked.discard(item_ref)

    def status(self, item_ref: str) -> _StubStatus:
        vals = self._items.get(item_ref)
        if vals is None:
            return _StubStatus(
                service=item_ref,
                registered=False,
                auth_blocked=item_ref in self._blocked,
            )
        hint = vals.get("user_id", "")[:2] + "***" if "user_id" in vals else vals.get("cert_name", "")
        return _StubStatus(
            service=item_ref,
            registered=True,
            display_hint=hint,
            fields=tuple(sorted(vals.keys())),
            auth_blocked=item_ref in self._blocked,
        )

    def open(self, item_ref: str, *, consumer: str) -> _StubItem:
        if item_ref in self._blocked:
            raise _StubAuthBlocked(item_ref)
        if item_ref not in self._items:
            raise _StubNotRegistered(item_ref)
        self.decrypt_count += 1
        return _StubItem(item_ref, self._items[item_ref])

    def resolve_hometax_cert_password(self, item_ref: str = "hometax", *, consumer: str) -> Any:
        ht = self.open(item_ref, consumer=consumer)
        dedicated = ht.secret_or_none("cert_password")
        if dedicated is not None:
            return SimpleNamespace(secret=dedicated, source=ht.item_ref)
        try:
            cert = self.open("cert", consumer=consumer)
            return SimpleNamespace(secret=cert.secret("password"), source=cert.item_ref)
        except Exception as exc:
            if type(exc).__name__ == "NotRegisteredError":
                return SimpleNamespace(secret=ht.secret("password"), source=ht.item_ref)
            raise

    def report_login(self, item_ref: str, *, ok: bool, reason: str = "", consumer: str) -> _StubStatus:
        self.reports.append((item_ref, ok, reason, consumer))
        if not ok and reason == "auth_rejected":
            self._blocked.add(item_ref)
        return self.status(item_ref)


def _fake_dpapi_encode(raw: str) -> str:
    return "dpapi:" + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _fake_dpapi_decode(token: str) -> str:
    assert token.startswith("dpapi:")
    return base64.b64decode(token[6:]).decode("utf-8")


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    configure_application(app)
    return app


# ---------------------------------------------------------------------------
# 1. vault_link.py 원본 바이트 일치 & 테스트 격리 가드
# ---------------------------------------------------------------------------

def test_vault_link_matches_original_when_present():
    local_link = Path(__file__).resolve().parents[1] / "vault_link.py"
    assert local_link.is_file()
    original = None
    for parent in local_link.parents:
        candidate = parent / "라이브러리" / "로그인금고" / "vault_link.py"
        if candidate.is_file():
            original = candidate
            break
    if original is None:
        pytest.skip("형제 저장소 라이브러리/로그인금고/vault_link.py가 없는 환경(CI 등)")
    assert local_link.read_bytes() == original.read_bytes()


def test_isolation_guard_blocks_real_localappdata_paths():
    with pytest.raises(RuntimeError, match="JHLoginVault"):
        assert_not_real_protected_path(_INITIAL_LOCALAPPDATA_ROOT / "JHLoginVault")
    with pytest.raises(RuntimeError, match="yangdoseoksa"):
        assert_not_real_protected_path(_INITIAL_LOCALAPPDATA_ROOT / "yangdoseoksa" / "hometax_credentials.json")


# ---------------------------------------------------------------------------
# 2. 홈택스 이중 읽기 + 3단계 인증서 비밀번호 우선순위 + 잠금 연동 (StubVault, CI 포함)
# ---------------------------------------------------------------------------

def test_hometax_dual_read_prefers_vault_over_legacy_and_falls_back(tmp_path, monkeypatch):
    stub = StubVault(tmp_path / "vault")
    monkeypatch.setattr(hometax_credentials, "open_vault", lambda **kw: stub)
    monkeypatch.setattr(hometax_credentials, "_protect", _fake_dpapi_encode)
    monkeypatch.setattr(hometax_credentials, "_unprotect", _fake_dpapi_decode)

    # 구형 파일만 있을 때: 폴백 읽기 + 파일 보존 + Secret 래핑
    hometax_credentials.STORE.parent.mkdir(parents=True, exist_ok=True)
    hometax_credentials.STORE.write_text(
        json.dumps(
            {
                "id": _fake_dpapi_encode("legacy_user"),
                "pw": _fake_dpapi_encode("LEGACY_PW_1111"),
                "cert_pw": _fake_dpapi_encode("LEGACY_CERT_2222"),
            }
        ),
        encoding="utf-8",
    )
    legacy_creds = hometax_credentials.load()
    assert legacy_creds.source == "legacy"
    assert legacy_creds.user_id == "legacy_user"
    assert legacy_creds.use_password(lambda s: s) == "LEGACY_PW_1111"
    assert legacy_creds.use_cert_password(lambda s: s) == "LEGACY_CERT_2222"
    assert "LEGACY_PW_1111" not in repr(legacy_creds)
    assert "LEGACY_CERT_2222" not in repr(legacy_creds)
    assert hometax_credentials.STORE.is_file()

    # 금고 등록 후: 금고가 구형 파일보다 우선
    stub.save("hometax", {"user_id": "vault_user", "password": "VAULT_HT_PW_3333"}, consumer="전자신고")
    vault_creds = hometax_credentials.load()
    assert vault_creds.source == "vault"
    assert vault_creds.user_id == "vault_user"
    assert vault_creds.use_password(lambda s: s) == "VAULT_HT_PW_3333"
    assert vault_creds.use_cert_password(lambda s: s) == "VAULT_HT_PW_3333"
    assert vault_creds.cert_source == "hometax"


def test_hometax_cert_password_three_level_priority_and_source_lock(tmp_path, monkeypatch):
    stub = StubVault(tmp_path / "vault")
    monkeypatch.setattr(hometax_credentials, "open_vault", lambda **kw: stub)

    # 3순위: hometax.password
    stub.save("hometax", {"user_id": "u1", "password": "HT_PW_BASE"}, consumer="전자신고")
    c3 = hometax_credentials.load()
    assert c3.cert_source == "hometax"
    assert c3.use_cert_password(lambda s: s) == "HT_PW_BASE"

    # 2순위: cert.password
    stub.save("cert", {"cert_name": "세무사인증서", "password": "CERT_PW_SHARED"}, consumer="전자신고")
    c2 = hometax_credentials.load()
    assert c2.cert_source == "cert"
    assert c2.use_cert_password(lambda s: s) == "CERT_PW_SHARED"

    # 1순위: hometax.cert_password
    stub.save(
        "hometax",
        {"user_id": "u1", "password": "HT_PW_BASE", "cert_password": "HT_CERT_DEDICATED"},
        consumer="전자신고",
    )
    c1 = hometax_credentials.load()
    assert c1.cert_source == "hometax"
    assert c1.use_cert_password(lambda s: s) == "HT_CERT_DEDICATED"

    # 출처가 cert인 상태에서 홈택스 인증서 창 거절 → cert가 잠겨 위택스·홈택스 모두 차단!
    stub.save("hometax", {"user_id": "u1", "password": "HT_PW_BASE"}, consumer="전자신고")
    c_from_cert = hometax_credentials.load()
    assert c_from_cert.cert_source == "cert"

    class _AlertField:
        def __init__(self, text: str = "") -> None:
            self._text = text

        def count(self) -> int:
            return 1

        def is_visible(self) -> bool:
            return True

        def filter(self, **kwargs: Any) -> Any:
            return self

        @property
        def first(self) -> Any:
            return self

        def inner_text(self) -> str:
            return self._text

    class _Frame:
        def locator(self, selector: str) -> Any:
            return _AlertField("인증서 로그인에 실패하였습니다.") if selector == "#alert_msg" else _AlertField()

    class _Page:
        def frame(self, name: str) -> Any:
            return _Frame()

    with pytest.raises(hometax_credentials.AuthRejectedError) as exc_info:
        hometax_login._sign(
            _Page(),
            c_from_cert.cert_password,
            source_service=c_from_cert.cert_source,
            vault=c_from_cert.vault,
        )
    assert exc_info.value.item_ref == "cert"
    assert stub.status("cert").auth_blocked is True
    assert stub.status("hometax").auth_blocked is False

    # 다음 홈택스·위택스 로드 모두 AUTH_BLOCKED cert로 중단
    with pytest.raises(hometax_credentials.AuthBlockedCredentialError) as ht_blocked:
        hometax_credentials.load()
    assert ht_blocked.value.item_ref == "cert"

    monkeypatch.setattr(wetax_login, "open_vault", lambda **kw: stub)
    with pytest.raises(wetax_login.AuthBlockedCredentialError) as wt_blocked:
        wetax_login.load()
    assert wt_blocked.value.item_ref == "cert"


def test_hometax_cli_exit_codes_need_login_3_and_auth_blocked_4(tmp_path, monkeypatch, capsys):
    stub = StubVault(tmp_path / "vault")
    monkeypatch.setattr(hometax_credentials, "open_vault", lambda **kw: stub)
    monkeypatch.setattr(hometax_runlog.checkpoint, "root", lambda: tmp_path)
    monkeypatch.setattr(
        hometax_login,
        "hometax_page",
        lambda: pytest.fail("미등록·잠김 상태에서는 Chrome을 열면 안 됨"),
    )

    # 미등록 → 종료 코드 3 + NEED_LOGIN hometax
    assert hometax_login.main(["login"]) == 3
    out3 = capsys.readouterr().out
    assert "NEED_LOGIN hometax" in out3

    assert hometax_login.main(["sign"]) == 3
    assert "NEED_LOGIN hometax" in capsys.readouterr().out

    assert hometax_conversion.main(["login", "양도소득세"]) == 3
    assert "NEED_LOGIN hometax" in capsys.readouterr().out

    # 잠김 상태(구형 파일이 있어도 폴백 금지!) → 종료 코드 4 + AUTH_BLOCKED hometax
    hometax_credentials.STORE.parent.mkdir(parents=True, exist_ok=True)
    hometax_credentials.STORE.write_text('{"id":"dpapi:x","pw":"dpapi:y"}', encoding="utf-8")
    stub.save("hometax", {"user_id": "u1", "password": "PW_BLOCKED"}, consumer="전자신고")
    stub.report_login("hometax", ok=False, reason="auth_rejected", consumer="전자신고")

    assert hometax_login.main(["login"]) == 4
    out4 = capsys.readouterr().out
    assert "AUTH_BLOCKED hometax" in out4
    assert "PW_BLOCKED" not in out4

    assert hometax_conversion.main(["login", "양도소득세"]) == 4
    out_conv4 = capsys.readouterr().out
    assert "AUTH_BLOCKED hometax" in out_conv4


def test_hometax_non_auth_notice_does_not_set_auth_blocked(tmp_path, monkeypatch):
    stub = StubVault(tmp_path / "vault")
    stub.save("hometax", {"user_id": "u1", "password": "PW_NORMAL"}, consumer="전자신고")
    msg = hometax_login._handle_notice_rejection(
        ["비밀번호 변경 안내\n확인"], target="hometax", vault=stub
    )
    assert "비밀번호 변경 안내" in msg
    assert stub.status("hometax").auth_blocked is False
    assert stub.reports == []


# ---------------------------------------------------------------------------
# 3. 위택스 이중 읽기 + 잠금 연동 + 종료 코드 3/4 + 순번 선택
# ---------------------------------------------------------------------------

def test_wetax_dual_read_vault_priority_and_legacy_fallback(tmp_path, monkeypatch):
    stub = StubVault(tmp_path / "vault")
    monkeypatch.setattr(wetax_login, "open_vault", lambda **kw: stub)
    monkeypatch.setattr(wetax_login, "_protect", _fake_dpapi_encode)
    monkeypatch.setattr(wetax_login, "_unprotect", _fake_dpapi_decode)

    # 구형 파일 폴백
    wetax_login.save("구형인증서", "LEGACY_WETAX_PW")
    sec_legacy = wetax_login.load()
    assert sec_legacy.source == "legacy"
    assert sec_legacy.certificate_name == "구형인증서"
    assert sec_legacy.use_password(lambda s: s) == "LEGACY_WETAX_PW"

    # 금고 cert 등록 후 금고 우선 + cert_index 지원 + Secret 객체 반환
    stub.save(
        "cert",
        {"cert_name": "공통인증서", "cert_index": "2", "password": "VAULT_CERT_PW_999"},
        consumer="전자신고",
    )
    sec_vault = wetax_login.load()
    assert sec_vault.source == "vault"
    assert sec_vault.certificate_name == "공통인증서"
    assert sec_vault.cert_index == 2
    assert sec_vault.use_password(lambda s: s) == "VAULT_CERT_PW_999"
    assert "VAULT_CERT_PW_999" not in repr(sec_vault)
    assert "VAULT_CERT_PW_999" not in str(sec_vault.password)


def test_wetax_auth_rejected_blocks_cert_and_cli_exits_3_and_4(tmp_path, monkeypatch, capsys):
    stub = StubVault(tmp_path / "vault")
    monkeypatch.setattr(wetax_login, "open_vault", lambda **kw: stub)

    # 미등록 → 종료 코드 3
    assert wetax_login.main(["login"]) == 3
    assert "NEED_LOGIN cert" in capsys.readouterr().out

    # 로그인 도중 인증서 비밀번호 오류 안내 → report_login("cert", ok=False, reason="auth_rejected")
    stub.save("cert", {"cert_name": "가상인증서", "password": "WRONG_CERT_PW_777"}, consumer="전자신고")
    secret = wetax_login.load()
    monkeypatch.setattr(native_login, "find_window", lambda: None)

    class _Btn:
        def count(self) -> int:
            return 1

        @property
        def first(self) -> Any:
            return self

        def click(self) -> None:
            pass

    class _Body:
        def inner_text(self) -> str:
            return "인증서 비밀번호가 틀렸습니다. (1/5회)"

    class _CertFrame:
        def locator(self, selector: str) -> Any:
            return _Body()

    class _Page:
        def goto(self, url: str) -> None:
            pass

        def on(self, name: str, handler: Any) -> None:
            pass

        def remove_listener(self, name: str, handler: Any) -> None:
            pass

        def locator(self, selector: str) -> Any:
            return _Btn()

    monkeypatch.setattr(wetax_login, "is_logged_in", lambda page: False)
    monkeypatch.setattr(wetax_login, "_cert_frame", lambda page: _CertFrame())
    monkeypatch.setattr(wetax_login, "enter_certificate", lambda frame, s: None)
    monkeypatch.setattr(wetax_login.time, "sleep", lambda sec: None)

    with pytest.raises(wetax_login.AuthRejectedError, match="재시도하지 않습니다"):
        wetax_login.login_page(_Page(), secret, timeout=5)

    assert stub.status("cert").auth_blocked is True

    # 잠김 상태에서는 구형 파일이 있어도 폴백하지 않고 종료 코드 4로 즉시 중단
    monkeypatch.setattr(wetax_login, "_protect", _fake_dpapi_encode)
    monkeypatch.setattr(wetax_login, "_unprotect", _fake_dpapi_decode)
    wetax_login.save("구형인증서", "OLD_PW")
    assert wetax_login.main(["login"]) == 4
    out4 = capsys.readouterr().out
    assert "AUTH_BLOCKED cert" in out4
    assert "WRONG_CERT_PW_777" not in out4


def test_wetax_cert_index_selects_certificate_when_name_is_empty():
    class _Item:
        def __init__(self, text: str) -> None:
            self._text = text
            self.selected = False

        def window_text(self) -> str:
            return self._text

        def descendants(self) -> list[Any]:
            return []

        def select(self) -> None:
            self.selected = True

    items = [_Item("인증서1"), _Item("인증서2")]
    native_login.select_certificate(items, "", cert_index=2)
    assert not items[0].selected and items[1].selected


# ---------------------------------------------------------------------------
# 4. UI 카드 팝업 연동 + 복호화 0회 상태 표시
# ---------------------------------------------------------------------------

def test_ui_hometax_and_wetax_card_popup_and_zero_decryption_status(qt_app, tmp_path, monkeypatch):
    stub = StubVault(tmp_path / "vault")
    stub.save("hometax", {"user_id": "taxuser01", "password": "UI_SECRET_HT_444"}, consumer="전자신고")
    stub.save("cert", {"cert_name": "세무사공통", "password": "UI_SECRET_CERT_555"}, consumer="전자신고")
    monkeypatch.setattr(hometax_credentials, "open_vault", lambda **kw: stub)
    monkeypatch.setattr(vault_ui, "is_vault_available", lambda: True)

    launched: list[tuple[str, bool]] = []

    def fake_open_card(service: str, *, sync_hometax_compat: bool = False, **kwargs: Any) -> tuple[bool, str]:
        launched.append((service, sync_hometax_compat))
        return True, f"{service} 설정 반영"

    monkeypatch.setattr(vault_ui, "open_card", fake_open_card)
    monkeypatch.setattr(ui_wetax.QInputDialog, "getText", lambda *a: pytest.fail("금고 사용 시 QInputDialog를 열면 안 됨"))

    ht_dlg = ui_hometax.HometaxDialog("증여세")
    wt_dlg = ui_wetax.WetaxDialog()
    try:
        # 복호화 0회로 등록 상태 표시
        assert stub.decrypt_count == 0
        assert "등록됨" in ht_dlg.vault_status_label.text()
        assert "ta***" in ht_dlg.vault_status_label.text()
        assert "UI_SECRET_HT_444" not in ht_dlg.vault_status_label.text()
        assert "등록됨" in wt_dlg.vault_status_label.text()
        assert "세무사공통" in wt_dlg.vault_status_label.text()
        assert "UI_SECRET_CERT_555" not in wt_dlg.vault_status_label.text()
        assert not ht_dlg.login_settings_button.isHidden()
        assert wt_dlg.login_settings_button.isHidden()

        # 버튼 클릭 → 카드 팝업 호출(홈택스는 호환 사본 연동 포함)
        ht_dlg.login_settings_button.click()
        wt_dlg.credentials_button.click()
        assert launched == [("hometax", True), ("cert", False)]

        # cert 잠김 시 위택스·홈택스(전용 cert_password 없음) 둘 다 잠김 표시(복호화 0회)
        stub.report_login("cert", ok=False, reason="auth_rejected", consumer="전자신고")
        ht_dlg.refresh_vault_status()
        wt_dlg.refresh_vault_status()
        assert stub.decrypt_count == 0
        assert "잠김" in ht_dlg.vault_status_label.text()
        assert "잠김" in wt_dlg.vault_status_label.text()
    finally:
        ht_dlg.close()
        wt_dlg.close()


def test_hometax_ui_shows_notice_when_vault_unavailable(qt_app, monkeypatch):
    monkeypatch.setattr(vault_ui, "is_vault_available", lambda: False)
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text: shown.append(text))
    dlg = ui_hometax.HometaxDialog("양도소득세")
    try:
        assert dlg.configure_hometax_login() is False
        assert shown and "로그인 금고" in shown[0]
    finally:
        dlg.close()


# ---------------------------------------------------------------------------
# 5. 비밀 원문 로그·예외 유출 0건 검증
# ---------------------------------------------------------------------------

def test_secret_never_leaks_to_stdout_or_runlog_on_exception(tmp_path, monkeypatch, capsys):
    sentinel_pw = "SENTINEL_HT_PW_9911"
    sentinel_cert = "SENTINEL_CERT_PW_8822"
    stub = StubVault(tmp_path / "vault")
    stub.save(
        "hometax",
        {"user_id": "taxuser", "password": sentinel_pw, "cert_password": sentinel_cert},
        consumer="전자신고",
    )
    monkeypatch.setattr(hometax_credentials, "open_vault", lambda **kw: stub)
    monkeypatch.setattr(hometax_runlog.checkpoint, "root", lambda: tmp_path)

    def exploding_page():
        creds = hometax_credentials.load()
        # 의도적으로 예외 메시지에 비밀 원문을 섞어 마스킹 차단을 검증한다.
        raw_pw = creds.use_password(lambda s: s)
        raw_cert = creds.use_cert_password(lambda s: s)
        raise RuntimeError(f"boom pw={raw_pw} cert={raw_cert}")

    monkeypatch.setattr(hometax_login, "hometax_page", exploding_page)
    rc = hometax_login.main(["login"])
    assert rc == 1
    out = capsys.readouterr().out
    assert sentinel_pw not in out
    assert sentinel_cert not in out

    log_files = list((tmp_path / "logs").glob("*.log"))
    assert log_files
    log_text = log_files[0].read_text(encoding="utf-8")
    assert sentinel_pw not in log_text
    assert sentinel_cert not in log_text
    assert "***" in log_text


# ---------------------------------------------------------------------------
# 6. 실제 `jhvault` 패키지 연동 통합 시험 (Windows/로컬 PC에서 실행)
# ---------------------------------------------------------------------------

def test_real_jhvault_hometax_compat_sync_and_v3_ownership_protection(real_jhvault, tmp_path, monkeypatch):
    jhv = hometax_credentials._load_jhvault_module()
    assert jhv is not None
    compat_path = tmp_path / "isolated_localappdata" / "yangdoseoksa" / "hometax_credentials.json"
    monkeypatch.setenv("JHVAULT_HOMETAX_COMPAT_PATH", str(compat_path))
    monkeypatch.setattr(hometax_credentials, "open_vault", lambda **kw: real_jhvault)

    # 1) 기존 미소유 옛 파일이 있고 금고에 hometax 미등록일 때 V3 소유권 보호로 삭제 금지
    compat_path.parent.mkdir(parents=True, exist_ok=True)
    compat_path.write_text('{"id":"dpapi:unowned","pw":"dpapi:unowned"}', encoding="utf-8")
    res_unowned = hometax_credentials.enable_hometax_compat(real_jhvault, sync_now=True)
    assert res_unowned is not None
    assert res_unowned.action == "skipped_not_owned"
    assert compat_path.is_file()

    # 2) save_from_file로 금고 저장 시 호환 사본 동기화 + 기존 미소유 파일은 aside에 보존
    txt = tmp_path / "ht.txt"
    txt.write_text("아이디: taxpro01\n비밀번호: REAL_VAULT_PW_1234\n", encoding="utf-8")
    masked = hometax_credentials.save_from_file(txt, vault=real_jhvault)
    assert masked == "ta******"
    assert real_jhvault.status("hometax").registered is True
    assert compat_path.is_file()
    assert "REAL_VAULT_PW_1234" not in compat_path.read_text(encoding="utf-8")
    assert list(real_jhvault.aside_dir.glob("*legacy-before-compat*"))

    # 3) load()로 실제 jhvault.Secret 수신 및 복호화 확인
    creds = hometax_credentials.load(vault=real_jhvault)
    assert creds.source == "vault"
    assert creds.user_id == "taxpro01"
    assert isinstance(creds.password, jhv.Secret)
    assert creds.use_password(lambda s: s) == "REAL_VAULT_PW_1234"
    assert creds.use_cert_password(lambda s: s) == "REAL_VAULT_PW_1234"

    # 4) cert 카드 추가 시 2순위 cert_source == "cert" + cert auth_rejected 시 금고 소유 호환 사본 자동 제거
    real_jhvault.save("cert", {"cert_name": "세무사인증서", "password": "REAL_CERT_PW_5678"}, consumer="전자신고")
    creds2 = hometax_credentials.load(vault=real_jhvault)
    assert creds2.cert_source == "cert"
    assert creds2.use_cert_password(lambda s: s) == "REAL_CERT_PW_5678"

    hometax_credentials.report_login("cert", ok=False, reason="auth_rejected", vault=real_jhvault)
    assert real_jhvault.status("cert").auth_blocked is True
    # 금고 소유 호환 사본은 잠금 시 즉시 제거되어 홈택스 조회 재시도 차단
    assert not compat_path.exists()

    # 5) 복호화 0회 UI 상태 조회 검증 (unprotect 호출 시 실패하는 백엔드)
    class _TrapBackend(FakeDpapiBackend):
        def unprotect(self, data: bytes, entropy: bytes | None) -> bytes:
            raise AssertionError("UI 상태 조회 중 복호화가 호출되었습니다.")

    trap_vault = jhv.Vault(real_jhvault.vault_dir, backend=_TrapBackend())
    ui_ht = vault_ui.inspect_status("hometax", vault=trap_vault)
    ui_cert = vault_ui.inspect_status("cert", vault=trap_vault)
    assert ui_ht.state == "blocked"
    assert ui_cert.state == "blocked"
    assert "REAL_VAULT_PW_1234" not in ui_ht.text
    assert "REAL_CERT_PW_5678" not in ui_cert.text


def test_real_jhvault_open_card_triggers_compat_sync(real_jhvault, tmp_path, monkeypatch):
    compat_path = tmp_path / "isolated_localappdata" / "yangdoseoksa" / "hometax_credentials.json"
    monkeypatch.setenv("JHVAULT_HOMETAX_COMPAT_PATH", str(compat_path))

    def fake_launcher(service: str, consumer: str, *, vault_dir: Path) -> bool:
        assert service == "hometax"
        assert consumer == "전자신고"
        assert vault_dir == real_jhvault.vault_dir
        real_jhvault.save(
            "hometax",
            {"user_id": "card_user", "password": "CARD_PW_7777"},
            consumer=consumer,
        )
        return True

    changed, msg = vault_ui.open_card(
        "hometax",
        sync_hometax_compat=True,
        vault=real_jhvault,
        launcher=fake_launcher,
    )
    assert changed is True
    assert "반영" in msg
    assert compat_path.is_file()
    assert "CARD_PW_7777" not in compat_path.read_text(encoding="utf-8")


def test_jhvault_disable_env_falls_back_to_legacy_for_hometax_and_wetax(tmp_path, monkeypatch):
    monkeypatch.setenv("JHVAULT_DISABLE", "1")
    monkeypatch.setattr(hometax_credentials, "_protect", _fake_dpapi_encode)
    monkeypatch.setattr(hometax_credentials, "_unprotect", _fake_dpapi_decode)
    monkeypatch.setattr(wetax_login, "_protect", _fake_dpapi_encode)
    monkeypatch.setattr(wetax_login, "_unprotect", _fake_dpapi_decode)

    assert hometax_credentials.open_vault() is None
    assert wetax_login.open_vault() is None
    assert vault_ui.is_vault_available() is False

    hometax_credentials.STORE.parent.mkdir(parents=True, exist_ok=True)
    hometax_credentials.STORE.write_text(
        json.dumps({"id": _fake_dpapi_encode("old_ht"), "pw": _fake_dpapi_encode("OLD_HT_PW")}),
        encoding="utf-8",
    )
    ht = hometax_credentials.load()
    assert ht.source == "legacy"
    assert ht.user_id == "old_ht"
    assert ht.use_password(lambda s: s) == "OLD_HT_PW"

    wetax_login.save("구형인증서", "OLD_WT_PW")
    wt = wetax_login.load()
    assert wt.source == "legacy"
    assert wt.certificate_name == "구형인증서"
    assert wt.use_password(lambda s: s) == "OLD_WT_PW"


def test_hometax_login_flow_reports_success_and_post_sign_cert_rejection(tmp_path, monkeypatch):
    from contextlib import contextmanager

    stub = StubVault(tmp_path / "vault")
    stub.save("hometax", {"user_id": "u1", "password": "HT_LOGIN_PW"}, consumer="전자신고")
    stub.save("cert", {"cert_name": "공통인증서", "password": "SHARED_CERT_PW"}, consumer="전자신고")
    monkeypatch.setattr(hometax_credentials, "open_vault", lambda **kw: stub)

    class _FakePage:
        def wait_for_load_state(self, state: str) -> None:
            pass

        def on(self, event: str, handler: Any) -> None:
            pass

    @contextmanager
    def _fake_browser():
        yield _FakePage()

    monkeypatch.setattr(hometax_login, "hometax_page", _fake_browser)
    monkeypatch.setattr(hometax_login, "is_logged_in", lambda page: False)
    monkeypatch.setattr(hometax_login, "wait_header", lambda page: "out")
    monkeypatch.setattr(hometax_login, "_cert_password", lambda page: None)
    monkeypatch.setattr(hometax_login, "_open_id_login", lambda page, uid, pw: None)
    monkeypatch.setattr(hometax_login, "_wait_cert_closed", lambda page: None)
    monkeypatch.setattr(hometax_login.popups, "handle", lambda page: [])

    # 1) 성공 흐름: hometax + cert 모두 ok=True 보고
    states = iter(["cert", "in", "in"])
    monkeypatch.setattr(hometax_login, "_wait_logged_in_or_cert", lambda page, notices=None: next(states))
    monkeypatch.setattr(hometax_login, "_sign", lambda page, pw, **kw: None)
    monkeypatch.setattr(hometax_login, "_cert_alert", lambda page: "")
    assert hometax_login.login() == "로그인했습니다."
    assert ("hometax", True, "", "전자신고") in stub.reports
    assert ("cert", True, "", "전자신고") in stub.reports

    # 2) 서명 직후 인증서 창에 비밀번호 오류 알림이 뜬 경우 → cert에 auth_rejected 보고
    states2 = iter(["cert"])
    monkeypatch.setattr(hometax_login, "_wait_logged_in_or_cert", lambda page, notices=None: next(states2))
    monkeypatch.setattr(hometax_login, "_cert_alert", lambda page: "비밀번호가 틀렸습니다.")
    with pytest.raises(hometax_credentials.AuthRejectedError) as rej:
        hometax_login.login()
    assert rej.value.item_ref == "cert"
    assert stub.status("cert").auth_blocked is True
    assert stub.status("hometax").auth_blocked is False

