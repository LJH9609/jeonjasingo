"""Playwright(동기) 클릭·확인 창 잠금. 홈택스·위택스 Python 쪽이 전용 Chrome에 붙을 때 한 번 건다.

누르기 직전에 그 요소의 글자(글자·value·title·aria-label·alt)와 요소가 든 창(WebSquare 알림 등)의 글자를 읽어
`submit_guard.check`에 넘긴다. 제출 계열이면 사용자 확인 블록 밖에서는 `SubmitBlocked`로 멈춘다. 글자를 읽지
못하면 누르지 않고 멈춘다(막는 쪽). 브라우저 확인 창(Dialog.accept)도 문구로 같은 판정을 한다.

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


def _read(target) -> tuple[str, str]:
    try:
        own, box = target.evaluate(LABEL_JS)
    except submit_guard.SubmitBlocked:
        raise
    except Exception as exc:
        raise submit_guard.SubmitBlocked(
            f"누를 요소의 글자를 읽지 못해 누르지 않았습니다(제출 단추일 수 있어 막습니다): {type(exc).__name__}") from None
    return str(own or ""), str(box or "")


def guard(target) -> None:
    """target(Locator·ElementHandle)을 누르기 전에 부른다."""
    submit_guard.check(*_read(target))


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
            guard(self)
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
                guard(self)
            return _original(self, key, *args, **kwargs)
        cls.press = press

        original_dispatch = cls.dispatch_event

        def dispatch_event(self, type, *args, _original=original_dispatch, **kwargs):
            if str(type).lower() in ("click", "dblclick", "mousedown", "mouseup", "pointerdown", "pointerup"):
                guard(self)
            return _original(self, type, *args, **kwargs)
        cls.dispatch_event = dispatch_event

    for cls in (Page, Frame):
        for name in ("click", "dblclick", "tap", "check"):
            original = getattr(cls, name)

            def method(self, selector, *args, _original=original, **kwargs):
                guard(self.locator(selector))
                return _original(self, selector, *args, **kwargs)
            setattr(cls, name, method)

        original_press = cls.press

        def press(self, selector, key, *args, _original=original_press, **kwargs):
            if key in _CLICK_KEYS:
                guard(self.locator(selector))
            return _original(self, selector, key, *args, **kwargs)
        cls.press = press

        original_dispatch = cls.dispatch_event

        def dispatch_event(self, selector, type, *args, _original=original_dispatch, **kwargs):
            if str(type).lower() in ("click", "dblclick", "mousedown", "mouseup", "pointerdown", "pointerup"):
                guard(self.locator(selector))
            return _original(self, selector, type, *args, **kwargs)
        cls.dispatch_event = dispatch_event

    original_accept = Dialog.accept

    def accept(self, *args, **kwargs):
        submit_guard.check_dialog(self.message)
        return original_accept(self, *args, **kwargs)
    Dialog.accept = accept
    Locator._submit_guard_installed = True
