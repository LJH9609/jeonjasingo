"""홈택스 화면 안 알림창(WebSquare confirm)을 정해진 규칙대로 닫는다."""
from __future__ import annotations

import time

# 알림 문구 일부 → 누를 버튼("confirm"/"cancel"). 2026-10-19 실측.
RULES = (
    ("세무대리인 전용", "confirm"),
    ("화면축소", "cancel"),
)

_BOX = "div[id$='_wframe']:has(input[id$='_wframe_btn_confirm']:visible)"


def visible_messages(page) -> list[str]:
    return [t.strip() for t in page.locator(_BOX).all_inner_texts()]


def _boxes_within(page, wait: float):
    """알림창이 뜰 때까지 wait초 동안 0.2초마다 본다. 없으면 기다리지 않고 바로 돌아온다."""
    deadline = time.monotonic() + wait
    while True:
        boxes = page.locator(_BOX)
        if boxes.count() or time.monotonic() >= deadline:
            return boxes
        time.sleep(0.2)


def handle(page, rounds: int = 5, wait: float = 1.5) -> list[str]:
    """규칙에 맞는 알림을 닫고 처리한 문구를 돌려준다. 규칙에 없는 알림은 그대로 둔다.

    알림이 wait초 안에 뜨지 않으면 더 기다리지 않는다(2026-10-20: 고정 대기 대신 폴링)."""
    done: list[str] = []
    for _ in range(rounds):
        boxes = _boxes_within(page, wait)
        handled = False
        # 겹친 알림은 나중에 뜬 것이 위에 있어 아래 알림의 버튼을 가린다(2026-10-23 실측). 위부터 닫는다.
        # 누르는 순간 알림이 다시 그려져 요소가 바뀌면 30초 기본 대기에 걸려 로그인이 실패했다(2026-10-29 실측).
        # 3초만 시도하고, 실패하면 다음 차례에 새 알림을 다시 찾는다.
        for i in reversed(range(boxes.count())):
            box = boxes.nth(i)
            try:
                text = box.inner_text(timeout=3000)
            except Exception:
                handled = True
                break
            for key, action in RULES:
                if key in text:
                    try:
                        box.locator(f"input[id$='_wframe_btn_{action}']").first.click(timeout=3000)
                        done.append(f"{action}: {text.strip()[:60]}")
                    except Exception:
                        pass
                    handled = True
                    break
            if handled:
                break
        if not handled:
            break
    return done
