"""첫 실제 제출 전 공동인증서 확인(안전장치 2, 2026-12-18 감독 승인).

실제 제출 흐름(홈택스 `conversion run`·`submit`, 위택스 `conversion run`·`submit`)이 제출 단계에 들어가기 전에, 이 PC의
공개 인증서 파일(NPKI 폴더의 signCert.der, 비밀이 아니다)에서 이름(CN)·발급자·만료일·일련번호를 읽어 사용자 전용
Windows 확인 창에 보여 준다. 「예」일 때만 진행하고, 확인한 인증서는 `%LOCALAPPDATA%\\yangdoseoksa\\cert_confirmed.json`에
남겨 같은 인증서면 다시 묻지 않는다. 검증만(prepare·--check)은 묻지 않는다.

- 개인키(signPri.key)·인증서 암호·로그인 금고 파일(`%LOCALAPPDATA%\\JHLoginVault`)은 읽지 않는다.
- 인증서가 여럿이면 이름 힌트(위택스 금고 항목의 cert_name, 비밀 아님)로 고르고, 못 고르면 후보를 모두 보여 준다.
- 만료된 인증서뿐이면 묻지 않고 멈춘다. 30일 안에 만료되면 창에 경고를 붙인다.
- 인증서 파일을 찾지 못하면(이동식 디스크·보안토큰 등) 그 사실을 보여 주고 묻는다. 이때는 기록하지 않아 매번 묻는다.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from pathlib import Path

import submit_guard

SOON_DAYS = 30


@dataclass(frozen=True)
class Certificate:
    subject: str
    issuer: str
    not_after: dt.datetime
    serial: str

    @property
    def key(self) -> str:
        return f"{self.issuer}|{self.serial}"

    def describe(self, now: dt.datetime) -> str:
        left = (self.not_after - now).days
        warn = " (만료됨)" if left < 0 else f" (만료 {left}일 전, 갱신 필요)" if left <= SOON_DAYS else ""
        return f"- {self.subject} / 발급: {self.issuer} / 만료일: {self.not_after:%Y-%m-%d}{warn} / 일련번호 {self.serial}"


class CertificateNotConfirmed(submit_guard.SubmitBlocked):
    """제출에 쓸 인증서를 사용자가 확인하지 않았다."""


# --- DER(X.509) 읽기: 표준 라이브러리만 쓴다(실행용 시스템 Python에 패키지를 더하지 않는다) ---

def _tlv(data: bytes, pos: int) -> tuple[int, int, int]:
    """(태그, 값 시작, 값 끝)."""
    tag = data[pos]
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7F
        if not 1 <= count <= 4:
            raise ValueError("DER 길이")
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    end = pos + length
    if end > len(data):
        raise ValueError("DER 길이")
    return tag, pos, end


def _children(data: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    items, pos = [], start
    while pos < end:
        item = _tlv(data, pos)
        items.append(item)
        pos = item[2]
    return items


_OIDS = {bytes([0x55, 0x04, 0x03]): "CN", bytes([0x55, 0x04, 0x0A]): "O", bytes([0x55, 0x04, 0x0B]): "OU"}


def _text(tag: int, raw: bytes) -> str:
    if tag == 0x1E:
        return raw.decode("utf-16-be", "replace")
    return raw.decode("utf-8" if tag == 0x0C else "latin-1", "replace")


def _name(data: bytes, start: int, end: int) -> dict[str, str]:
    found: dict[str, str] = {}
    for _, s1, e1 in _children(data, start, end):  # SET
        for _, s2, e2 in _children(data, s1, e1):  # SEQUENCE(OID, 값)
            parts = _children(data, s2, e2)
            if len(parts) == 2 and parts[0][0] == 0x06:
                attr = _OIDS.get(data[parts[0][1]:parts[0][2]])
                if attr and attr not in found:
                    found[attr] = _text(parts[1][0], data[parts[1][1]:parts[1][2]])
    return found


def _time(tag: int, raw: bytes) -> dt.datetime:
    text = raw.decode("ascii").rstrip("Z")
    if tag == 0x17:  # UTCTime YYMMDDHHMMSS
        year = int(text[:2])
        text = ("19" if year >= 50 else "20") + text
    return dt.datetime.strptime(text[:14], "%Y%m%d%H%M%S")


def parse(der: bytes) -> Certificate:
    _, s, e = _tlv(der, 0)  # Certificate
    _, s, e = _children(der, s, e)[0]  # TBSCertificate
    parts = _children(der, s, e)
    if parts and parts[0][0] == 0xA0:  # [0] version
        parts = parts[1:]
    serial = der[parts[0][1]:parts[0][2]].hex().upper().lstrip("0") or "0"
    issuer = _name(der, parts[2][1], parts[2][2])
    validity = _children(der, parts[3][1], parts[3][2])
    not_after = _time(validity[1][0], der[validity[1][1]:validity[1][2]])
    subject = _name(der, parts[4][1], parts[4][2])
    return Certificate(subject=subject.get("CN", "(이름 없음)"),
                       issuer=issuer.get("O") or issuer.get("CN", "(발급자 없음)"),
                       not_after=not_after, serial=serial)


def npki_roots() -> list[Path]:
    roots = []
    profile = os.environ.get("USERPROFILE")
    if profile:
        roots.append(Path(profile) / "AppData" / "LocalLow" / "NPKI")
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(env):
            roots.append(Path(os.environ[env]) / "NPKI")
    return roots


def find_certificates(roots: list[Path] | None = None) -> list[Certificate]:
    """NPKI\\<발급기관>\\USER\\<인증서>\\signCert.der(공개 인증서)만 읽는다. 같은 인증서는 한 번만."""
    found: dict[str, Certificate] = {}
    for root in roots if roots is not None else npki_roots():
        try:
            paths = sorted(root.glob("*/USER/*/signCert.der"))
        except OSError:
            continue
        for path in paths:
            try:
                cert = parse(path.read_bytes())
            except (OSError, ValueError, IndexError):
                continue
            found.setdefault(cert.key, cert)
    return list(found.values())


def store_path() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "cert_confirmed.json"


def _confirmed(store: Path) -> set[str]:
    try:
        return {entry["key"] for entry in json.loads(store.read_text(encoding="utf-8")).get("confirmed", [])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()


def _remember(store: Path, key: str, certs: list[Certificate], now: dt.datetime) -> None:
    try:
        data = json.loads(store.read_text(encoding="utf-8"))
        entries = list(data.get("confirmed", []))
    except (OSError, ValueError, AttributeError):
        entries = []
    entries.append({"key": key, "at": now.isoformat(timespec="seconds"),
                    "certificates": [{"subject": c.subject, "issuer": c.issuer,
                                      "not_after": c.not_after.strftime("%Y-%m-%d"), "serial": c.serial}
                                     for c in certs]})
    store.parent.mkdir(parents=True, exist_ok=True)
    temporary = store.with_suffix(".tmp")
    temporary.write_text(json.dumps({"confirmed": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, store)


def candidates(certs: list[Certificate], hint: str = "") -> list[Certificate]:
    if hint:
        named = [c for c in certs if hint in c.subject]
        if len(named) == 1:
            return named
    return certs


def confirm_before_submit(site: str, hint: str = "", *, roots: list[Path] | None = None,
                          store: Path | None = None, now: dt.datetime | None = None) -> str:
    """제출 단계 전에 부른다. 이미 확인한 인증서면 조용히 지나가고, 아니면 사용자 확인 창을 띄운다.
    확인을 못 받으면 `CertificateNotConfirmed`. 돌려주는 글은 화면 기록용(비밀 없음)."""
    now = now or dt.datetime.now()
    store = store or store_path()
    certs = find_certificates(roots)
    chosen = candidates(certs, hint)
    usable = [c for c in chosen if c.not_after >= now]
    if chosen and not usable:
        raise CertificateNotConfirmed(
            "제출에 쓸 공동인증서가 만료됐습니다: " + ", ".join(f"{c.subject}({c.not_after:%Y-%m-%d})" for c in chosen)
            + ". 인증서를 갱신한 뒤 다시 진행하세요.")
    key = "+".join(sorted(c.key for c in usable))
    if usable and key in _confirmed(store):
        return "제출에 쓸 공동인증서는 전에 사용자가 확인한 것입니다."
    if usable:
        head = ("제출에 쓸 공동인증서가 맞는지 확인하세요." if len(usable) == 1 else
                f"이 PC에 공동인증서가 {len(usable)}개 있어 어느 것을 쓸지 정하지 못했습니다. "
                "제출에 쓸 인증서가 이 가운데 있고 홈택스·위택스 인증서 창에서 그것을 고를지 확인하세요.")
        lines = [f"[{site}] 첫 실제 제출 전 인증서 확인", head, "", *(c.describe(now) for c in usable)]
    else:
        lines = [f"[{site}] 첫 실제 제출 전 인증서 확인",
                 "이 PC의 NPKI 폴더에서 공동인증서 파일을 찾지 못했습니다(이동식 디스크·보안토큰일 수 있습니다).",
                 "제출에 쓸 인증서를 직접 확인했을 때만 「예」를 누르세요. 이 경우는 매번 묻습니다."]
    print(f"STEP 인증서 확인 대기({site})", flush=True)
    if not submit_guard.ask(submit_guard.CERT_TITLE, [*lines, "", "맞으면 「예」, 아니면 「아니요」를 누르세요."]):
        raise CertificateNotConfirmed("제출에 쓸 공동인증서를 사용자가 확인하지 않아 제출 단계로 가지 않았습니다. "
                                      "(AI·자동 작업은 이 확인 창을 누르지 않고 멈춥니다.)")
    if usable:
        _remember(store, key, usable, now)
        return "제출에 쓸 공동인증서를 사용자가 확인했습니다. 같은 인증서면 다음부터 묻지 않습니다."
    return "인증서 파일을 찾지 못했지만 사용자가 직접 확인했습니다."
