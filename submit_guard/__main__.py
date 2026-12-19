"""`python -m submit_guard ask`: 표준 입력의 JSON {"what": ..., "details": [...]}로 사용자 전용 확인 창을 띄운다.

위택스 Node 쪽(wetax/submit_guard.mjs)이 제출 단추를 누르기 직전에 부른다. 「예」면 종료 코드 0, 아니면 1.
이 명령을 실행해도 창의 「예」는 사용자만 누른다(AI는 누르지 않는다).
"""
from __future__ import annotations

import json
import sys

import submit_guard


def main(argv: list[str]) -> int:
    if argv != ["ask"]:
        print(__doc__)
        return 2
    try:
        request = json.loads(sys.stdin.read() or "{}")
        what = str(request.get("what") or "제출")
        details = [str(line) for line in request.get("details") or []]
    except (ValueError, AttributeError, TypeError):
        return 1
    ok = submit_guard.ask(submit_guard.TITLE, [f"프로그램이 다음을 누르려 합니다: {what}", *details, "",
                                                "화면을 보고 직접 확인했으면 「예」, 아니면 「아니요」를 누르세요."])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
