"""홈택스 아이디·비밀번호를 Windows DPAPI로 암호화해 보관한다.

평문 파일은 한 번 읽어 암호문으로 옮길 뿐 고치거나 지우지 않는다. 값은 화면·기록에 내지 않는다.
"""
from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path

STORE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "yangdoseoksa" / "hometax_credentials.json"

_ID_KEYS = ("아이디", "id", "userid", "user")
_PW_KEYS = ("비밀번호", "비번", "pw", "password", "pass")


def _protect(text: str) -> str:
    import win32crypt
    blob = win32crypt.CryptProtectData(text.encode("utf-8"), "hometax", None, None, None, 0)
    return "dpapi:" + base64.b64encode(blob).decode()


def _unprotect(token: str) -> str:
    import win32crypt
    if not token.startswith("dpapi:"):
        raise ValueError("암호화되지 않은 값은 읽지 않습니다.")
    return win32crypt.CryptUnprotectData(base64.b64decode(token[6:]), None, None, None, 0)[1].decode("utf-8")


def parse_text(text: str) -> tuple[str, str]:
    """'아이디: x' / '비밀번호: y' 꼴을 먼저 찾고, 없으면 빈 줄을 뺀 첫 두 줄을 쓴다."""
    found: dict[str, str] = {}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        match = re.match(r"^\s*([^:：=]+?)\s*[:：=]\s*(\S.*?)\s*$", line)
        if not match:
            continue
        key = match.group(1).replace(" ", "").lower()
        if any(k in key for k in _PW_KEYS):
            found.setdefault("pw", match.group(2))
        elif any(k in key for k in _ID_KEYS):
            found.setdefault("id", match.group(2))
    if "id" in found and "pw" in found:
        return found["id"], found["pw"]
    if len(lines) >= 2 and not found:
        return lines[0], lines[1]
    raise ValueError("아이디·비밀번호를 찾지 못했습니다. '아이디: …' / '비밀번호: …' 두 줄로 적어 주세요.")


def save_from_file(path: Path) -> str:
    text = path.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            decoded = text.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("파일 인코딩을 읽지 못했습니다(UTF-8·CP949).")
    user_id, password = parse_text(decoded)
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps({"id": _protect(user_id), "pw": _protect(password)}), encoding="utf-8")
    return user_id[:2] + "*" * max(len(user_id) - 2, 0)


def load() -> tuple[str, str]:
    if not STORE.exists():
        raise FileNotFoundError("저장된 홈택스 로그인 정보가 없습니다. 먼저 save 명령을 실행하세요.")
    data = json.loads(STORE.read_text(encoding="utf-8"))
    return _unprotect(data["id"]), _unprotect(data["pw"])
