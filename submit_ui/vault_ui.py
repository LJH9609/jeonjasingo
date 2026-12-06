"""신고 창(`submit_ui`)용 공통 로그인 금고 상태 조회(복호화 0회) 및 카드 팝업 연동."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hometax import credentials as hometax_credentials
from wetax import login as wetax_login

_LABELS = {
    "hometax": "홈택스",
    "cert": "공동인증서",
}


@dataclass(frozen=True)
class VaultUiStatus:
    """화면에 표시할 비밀 없는 금고 상태 요약."""

    service: str
    label: str
    state: str
    text: str
    style: str
    vault_available: bool


def is_vault_available() -> bool:
    """현재 환경에서 공통 로그인 금고를 사용할 수 있는지 확인한다(복호화 없음)."""
    link = hometax_credentials._import_vault_link()
    if link is None or link.is_disabled():
        return False
    return link.find_vault_package() is not None


def _has_legacy_file(service: str) -> bool:
    if service == "hometax":
        return hometax_credentials._validate_store_path(hometax_credentials.STORE).is_file()
    if service == "cert":
        return wetax_login._validate_store_path(wetax_login.STORE).is_file()
    return False


def inspect_status(service: str, *, vault: Any = None) -> VaultUiStatus:
    """복호화 없이 금고 등록·잠금·손상 상태와 구형 파일 존재 여부만 조회한다."""
    label = _LABELS.get(service, service)
    has_legacy = _has_legacy_file(service)
    active_vault = vault if vault is not None else hometax_credentials.open_vault()

    if active_vault is None:
        if has_legacy:
            return VaultUiStatus(
                service=service,
                label=label,
                state="legacy",
                text=f"로그인 금고({label}): 미연결 · 구형 암호화 파일 사용 중",
                style="color:#7a4f01;",
                vault_available=False,
            )
        return VaultUiStatus(
            service=service,
            label=label,
            state="unavailable",
            text=f"로그인 금고({label}): 미연결(금고 미설치 또는 비활성화)",
            style="color:#666;",
            vault_available=False,
        )

    st = active_vault.status(service)
    if st.auth_blocked:
        return VaultUiStatus(
            service=service,
            label=label,
            state="blocked",
            text=f"로그인 금고({label}): ⚠ 잠김(직전 비밀번호 거절) — 설정에서 비밀번호를 확인하세요",
            style="color:#b00020;font-weight:bold;",
            vault_available=True,
        )

    if st.corrupted:
        return VaultUiStatus(
            service=service,
            label=label,
            state="corrupted",
            text=f"로그인 금고({label}): ⚠ 금고 파일 손상 — 설정에서 다시 저장하세요",
            style="color:#b00020;font-weight:bold;",
            vault_available=True,
        )

    if st.registered:
        if service == "hometax" and "cert_password" not in getattr(st, "fields", ()):
            cert_st = active_vault.status("cert")
            if cert_st.auth_blocked:
                return VaultUiStatus(
                    service=service,
                    label=label,
                    state="blocked",
                    text="로그인 금고(홈택스): ⚠ 공동인증서 잠김(직전 비밀번호 거절) — 설정에서 비밀번호를 확인하세요",
                    style="color:#b00020;font-weight:bold;",
                    vault_available=True,
                )
        hint = f" ({st.display_hint})" if st.display_hint else ""
        return VaultUiStatus(
            service=service,
            label=label,
            state="registered",
            text=f"로그인 금고({label}): ● 등록됨{hint}",
            style="color:#1b5e20;",
            vault_available=True,
        )

    if has_legacy:
        return VaultUiStatus(
            service=service,
            label=label,
            state="legacy",
            text=f"로그인 금고({label}): ○ 미등록 (구형 암호화 파일 사용 중 — 설정에서 금고 등록 권장)",
            style="color:#7a4f01;",
            vault_available=True,
        )

    return VaultUiStatus(
        service=service,
        label=label,
        state="missing",
        text=f"로그인 금고({label}): ○ 미등록 — 설정에서 등록하세요",
        style="color:#555;",
        vault_available=True,
    )


def open_card(
    service: str,
    *,
    consumer: str = hometax_credentials.CONSUMER,
    sync_hometax_compat: bool = False,
    vault: Any = None,
    launcher: Any = None,
) -> tuple[bool, str]:
    """별도 프로세스로 공통 금고 카드 입력 창을 띄우고 변경 여부를 돌려준다."""
    jhv = hometax_credentials._load_jhvault_module()
    active_vault = vault if vault is not None else hometax_credentials.open_vault()
    if (jhv is None and launcher is None) or active_vault is None:
        link = hometax_credentials._import_vault_link()
        msg = getattr(link, "NOT_FOUND_MESSAGE", "로그인 금고가 이 PC에 없습니다.")
        raise RuntimeError(msg)

    launch_fn = launcher if launcher is not None else jhv.launch_card_subprocess
    changed = bool(launch_fn(service, consumer, vault_dir=active_vault.vault_dir))
    if changed and sync_hometax_compat and service == "hometax":
        if active_vault.status("hometax").registered:
            hometax_credentials.enable_hometax_compat(active_vault, sync_now=True, consumer=consumer)
    label = _LABELS.get(service, service)
    if changed:
        return True, f"{label} 로그인 설정을 반영했습니다."
    return False, ""
