"""원본을 바꾸지 않는 Y13 입력 점검. 공식 위택스 형식·내용 검증과 구분한다."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Filing:
    path: Path
    sha256: str
    records: int
    # 위택스 신고 목록과 견줄 값(양도석사 docs/wetax-y13-layout-20261210.md의 자리). 읽지 못하면 빈 값·None이다
    owner: str = field(default="", repr=False)  # 02 납세자 성명 23~102
    year: str = ""  # 02 귀속연도 530~533
    payable: int | None = None  # 03 합계 줄(줄 구분 1·세율구분 00) 납부할 세액 209~222

    def verify_unchanged(self) -> None:
        if hashlib.sha256(self.path.read_bytes()).hexdigest() != self.sha256:
            raise ValueError("신고 파일이 변경되었습니다. 다시 선택하고 검증하세요.")


def check_file(path: Path) -> Filing:
    """2026-10-23 표본의 단일 납세자 C116300 Y13만 받는다. 원문 값은 출력하지 않는다."""
    path = path.resolve(strict=True)
    if path.suffix.upper() != ".Y13":
        raise ValueError("위택스 양도소득분 신고 파일(.Y13)을 선택하세요. 홈택스 .01 파일은 받지 않습니다.")
    raw = path.read_bytes()
    try:
        raw.decode("cp949", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("Y13 파일의 문자 인코딩을 읽지 못했습니다.") from exc
    rows = raw.splitlines()
    if len(rows) < 3 or rows[0][:9] != b"01C116300" or rows[1][:9] != b"02C116300":
        raise ValueError("지원하는 단일 납세자 양도소득분 Y13 구조가 아닙니다.")
    if len(rows[0]) != 161 or len(rows[1]) != 962:
        raise ValueError("확인된 Y13 표본과 기본 레코드 길이가 다릅니다. 규격 확인이 필요합니다.")
    if any(row[:9] != b"03C116300" or len(row) != 250 for row in rows[2:]):
        raise ValueError("확인된 Y13 세율별 레코드 구조가 아닙니다. 여러 납세자 파일은 지원하지 않습니다.")
    year = rows[1][529:533].decode("cp949", "replace")
    totals = [row[208:222].decode("cp949", "replace") for row in rows[2:] if row[9:10] == b"1" and row[11:13] == b"00"]
    readable = len(totals) == 1 and re.fullmatch(r"-?[0-9]+", totals[0])
    return Filing(path, hashlib.sha256(raw).hexdigest(), len(rows),
                  owner=rows[1][22:102].decode("cp949", "replace").strip(),
                  year=year if re.fullmatch(r"[0-9]{4}", year) else "",
                  payable=int(totals[0]) if readable else None)
