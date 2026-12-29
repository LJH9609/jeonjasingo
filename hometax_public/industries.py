"""국세청 공개 연간 엑셀에서 업종을 조회한다."""

from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from io import BytesIO
import re
from urllib.request import urlopen

from openpyxl import load_workbook

SOURCE = "https://www.nts.go.kr/nts/na/ntt/selectNttInfo.do?nttSn=1350751"
URL = "https://www.nts.go.kr/comm/nttFileDownload.do?fileKey=e002b28d867217c759da0e1459ede828"
DIGEST = "ebd3fc0fcb92636c3e9cfc5e46af144d665e1e1e860e38e29d4e5b37c0752a4d"
HEADER = (
    "귀속연도",
    "업종코드",
    "업태명",
    "중분류",
    "세분류",
    "세세분류",
    "적용기준내용",
    "단순경비율\n(일반율)",
    "단순경비율\n(초과율)",
    "기준경비율\n(일반율)",
)


@dataclass(frozen=True)
class Industry:
    year: int
    code: str
    sector: str
    group: str
    category: str
    name: str
    scope: str
    simple_rate: float
    excess_rate: float
    standard_rate: float
    source: str = SOURCE


def download() -> bytes:
    with urlopen(URL, timeout=20) as response:
        return response.read(1024 * 1024)


@cache
def catalog() -> dict[str, Industry]:
    data = download()
    if sha256(data).hexdigest() != DIGEST:
        raise RuntimeError("국세청 공개 파일이 달라졌습니다. 원본을 다시 확인하세요.")
    book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        rows = iter(book.active.values)
        if next(rows) != HEADER:
            raise RuntimeError("업종표 열 구성이 다릅니다.")
        result = {}
        for year, code, *fields in rows:
            if year != "2025" or code in result or not re.fullmatch("[0-9]{6}", code):
                raise RuntimeError("업종표 연도 또는 코드가 잘못되었습니다.")
            result[code] = Industry(int(year), code, *fields)
        return result
    finally:
        book.close()


def industry(year: int, code: str) -> Industry | None:
    """검증한 연도에서 코드가 없을 때만 None을 반환한다. 경비율 단위는 %."""
    if year != 2025 or not isinstance(code, str) or not re.fullmatch("[0-9]{6}", code):
        raise ValueError("2025년 귀속과 여섯 자리 업종코드만 지원합니다.")
    return catalog().get(code)
