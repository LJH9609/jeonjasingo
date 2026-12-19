"""Playwright(동기) 클릭·확인 창 잠금. 홈택스·위택스 Python 쪽이 전용 Chrome에 붙을 때 한 번 건다.

누르기 직전에 그 요소의 글자(글자·value·title·aria-label·alt)와 요소가 든 창(WebSquare 알림 등)의 글자를 읽어
`submit_guard.check`에 넘긴다. 제출 계열이면 사용자 확인 블록 밖에서는 `SubmitBlocked`로 멈춘다. 글자를 읽지
못하면 누르지 않고 멈춘다(막는 쪽). 다만 기다려도 요소가 하나도 없으면 `TargetNotFound`(제출 잠금 아님)로 알린다. 브라우저 확인 창(Dialog.accept)도 문구로 같은 판정을 한다.

인증서 선택창(홈택스 dscert·위택스 cxsignIfr 프레임) 안은 판정하지 않는다(로그인 서명은 허용,
2026-12-18 감독 승인. 인증서 줄 글자로 로그인이 막히지 않게). 로그인 뒤의 제출 서명은 `hometax.login._sign(purpose="submit")`이 따로 막는다. `evaluate("e => e.click()")`처럼 페이지 스크립트로 누르는
길은 여기서 잡지 못하므로 그런 코드를 쓰지 않는다(시험 `test_no_script_clicks_hidden_from_the_lock`).
"""
from __future__ import annotations

import submit_guard

LABEL_JS = """e => {
  const pick = v => (v == null ? "" : String(v));
  const own = [e.innerText, e.value, e.getAttribute && e.getAttribute("title"),
               e.getAttribute && e.getAttribute("aria-label"), e.getAttribute && e.getAttribute("alt")]
    .map(pick).filter(Boolean).join(" ");
  if (["dscert", "cxsignIfr"].includes(window.name)) return ["", ""];  // 인증서 선택창: 로그인 서명은 허용
  const box = e.closest && e.closest("[id$='_wframe'], .w2popup_window, .w2group, [role='dialog'], .ui-dialog, dialog");
  return [own, box ? pick(box.innerText) : ""];
}"""

_CLICK_KEYS = {"Enter", "NumpadEnter", " ", "Space"}


class TargetNotFound(TimeoutError):
    """누를 요소가 기다리는 동안 화면에 없었다(제출 잠금이 아니다). 기존 `except TimeoutError` 처리에도 걸린다.

    2026-12-19: Chrome을 새로 띄운 직후 머리글 「로그인」이 30초 동안 안 보여 글자 읽기가 시간 초과로 끝났는데,
    「글자를 읽지 못함(제출 단추일 수 있음)」으로 나와 실제 원인이 가려졌다. 요소가 하나도 없을 때만 이 오류로 낸다."""


def _selector(target) -> str:
    text = repr(target)
    start = text.find("selector=")
    return (text[start + len("selector="):].rstrip(">") if start >= 0 else text)[:120]


def _read(target, timeout: float | None = None) -> tuple[str, str]:
    """요소 글자와 든 창 글자를 읽는다. Locator는 요소가 붙을 때까지 timeout(밀리초, 없으면 Playwright 기본)만 기다린다.

    기다려도 요소가 하나도 없으면 `TargetNotFound`. 요소가 있는데 못 읽거나(여러 개·떨어져 나감 등) 확인할 수 없으면
    지금처럼 누르지 않고 `SubmitBlocked`로 막는다."""
    try:
        if timeout is not None and _is_locator(target):
            own, box = target.evaluate(LABEL_JS, timeout=timeout)
        else:
            own, box = target.evaluate(LABEL_JS)
    except submit_guard.SubmitBlocked:
        raise
    except Exception as exc:
        if _is_locator(target) and type(exc).__name__ == "TimeoutError" and _count(target) == 0:
            raise TargetNotFound(
                f"누를 요소를 찾지 못했습니다(화면에 없음, 제출 잠금 아님): {_selector(target)}") from None
        raise submit_guard.SubmitBlocked(
            f"누를 요소의 글자를 읽지 못해 누르지 않았습니다(제출 단추일 수 있어 막습니다): {type(exc).__name__}") from None
    return str(own or ""), str(box or "")


def _is_locator(target) -> bool:
    return hasattr(target, "count") and hasattr(target, "filter")


def _count(target) -> int:
    """요소 수. 세지 못하면 -1(없다고 보지 않는다 → 막는 쪽)."""
    try:
        return int(target.count())
    except Exception:
        return -1


def guard(target, timeout: float | None = None) -> None:
    """target(Locator·ElementHandle)을 누르기 전에 부른다. timeout은 누르는 호출에 준 값(밀리초)."""
    submit_guard.check(*_read(target, timeout))


def install() -> None:
    """Locator·Page·Frame·ElementHandle의 클릭류와 Dialog.accept에 잠금을 건다. 여러 번 불러도 한 번만 건다."""
    try:
        from playwright.sync_api import Dialog, ElementHandle, Frame, Locator, Page
    except ImportError:  # Playwright가 없으면 누를 브라우저도 없다(UI용 .venv 시험)
        return
    if getattr(Locator, "_submit_guard_installed", False):
        return

    def wrap_target(cls, name):
        original = getattr(cls, name)

        def method(self, *args, **kwargs):
            guard(self, kwargs.get("timeout"))
            return original(self, *args, **kwargs)
        method.__wrapped__ = original
        setattr(cls, name, method)

    for cls in (Locator, ElementHandle):
        for name in ("click", "dblclick", "tap", "check", "set_checked"):
            wrap_target(cls, name)

    for cls in (Locator, ElementHandle):
        original_press = cls.press

        def press(self, key, *args, _original=original_press, **kwargs):
            if key in _CLICK_KEYS:
                guard(self, kwargs.get("timeout"))
            return _original(self, key, *args, **kwargs)
        cls.press = press

        original_dispatch = cls.dispatch_event

        def dispatch_event(self, type, *args, _original=original_dispatch, **kwargs):
            if str(type).lower() in ("click", "dblclick", "mousedown", "mouseup", "pointerdown", "pointerup"):
                guard(self, kwargs.get("timeout"))
            return _original(self, type, *args, **kwargs)
        cls.dispatch_event = dispatch_event

    for cls in (Page, Frame):
        for name in ("click", "dblclick", "tap", "check"):
            original = getattr(cls, name)

            def method(self, selector, *args, _original=original, **kwargs):
                guard(self.locator(selector), kwargs.get("timeout"))
                return _original(self, selector, *args, **kwargs)
            setattr(cls, name, method)

        original_press = cls.press

        def press(self, selector, key, *args, _original=original_press, **kwargs):
            if key in _CLICK_KEYS:
                guard(self.locator(selector), kwargs.get("timeout"))
            return _original(self, selector, key, *args, **kwargs)
        cls.press = press

        original_dispatch = cls.dispatch_event

        def dispatch_event(self, selector, type, *args, _original=original_dispatch, **kwargs):
            if str(type).lower() in ("click", "dblclick", "mousedown", "mouseup", "pointerdown", "pointerup"):
                guard(self.locator(selector), kwargs.get("timeout"))
            return _original(self, selector, type, *args, **kwargs)
        cls.dispatch_event = dispatch_event

    original_accept = Dialog.accept

    def accept(self, *args, **kwargs):
        submit_guard.check_dialog(self.message)
        return original_accept(self, *args, **kwargs)
    Dialog.accept = accept
    Locator._submit_guard_installed = True
