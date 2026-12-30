"""신고 대조와 가상 기장 자료 대조에 공통인 세 가지 판정."""

from .checkpoint import COMPARE_SAME as SAME

DIFFERENT, UNKNOWN = "다름", "확인 못 함"


def verdict(file_value: str, screen_value: str) -> str:
    if not file_value or not screen_value:
        return UNKNOWN
    return SAME if file_value == screen_value else DIFFERENT
