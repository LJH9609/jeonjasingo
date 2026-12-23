import types
"""홈택스 자동 신고 흐름의 대기 규칙: 고정 대기 대신 조건 폴링, 제출 중 전자서명창 자동 처리(가짜 화면)."""
import time
from pathlib import Path

import pytest

from fake_hometax import body
from hometax import conversion, popups


class Locator:
    def __init__(self, items=None, text=""):
        self.items = items or []
        self.text = text
        self.clicks = []

    def count(self):
        return len(self.items)

    def nth(self, i):
        return self.items[i]

    def inner_text(self, **kwargs):
        return self.text

    def locator(self, selector):
        self.clicks.append(selector)
        return self

    @property
    def first(self):
        return self

    @property
    def last(self):  # 알림 목록이면 맨 위(마지막) 알림
        return self.items[-1] if self.items and isinstance(self.items[-1], Locator) else self

    def click(self, **kwargs):
        self.clicks.append("click")

    def all_inner_texts(self):
        return [b.text for b in self.items]

    def filter(self, **kwargs):
        return self


class Page:
    def __init__(self, boxes=None, body="", visible=()):
        self.boxes = list(boxes or [])
        self.body = body
        self.visible = set(visible)

    def locator(self, selector):
        if selector == popups._BOX:
            return Locator(self.boxes)
        if selector == "body":
            return Locator(text=self.body)
        return Locator()

    def get_by_text(self, text, exact=False):
        return Locator([1] if any(text in v for v in self.visible) else [])

    def is_detached(self):
        return False

    @property
    def frames(self):  # 본문이 곧 유일한 프레임
        return [self]


def test_popup_handler_waits_one_round_only_when_nothing_is_shown():
    started = time.monotonic()
    assert popups.handle(Page(), rounds=5, wait=0.3) == []
    assert 0.3 <= time.monotonic() - started < 1.0  # rounds × wait가 아니라 한 번만 기다린다


def test_popup_handler_closes_known_notices_and_leaves_unknown_ones():
    known = Locator(text="세무대리인 전용 화면입니다")
    unknown = Locator(text="알 수 없는 안내")
    page = Page(boxes=[known, unknown])
    done = popups.handle(page, rounds=1, wait=0)
    assert done == ["confirm: 세무대리인 전용 화면입니다"]
    assert known.clicks == ["input[id$='_wframe_btn_confirm']", "click"] and unknown.clicks == []


def test_stacked_notices_are_closed_from_the_top_one():
    # 나중에 뜬 알림이 위에서 아래 알림의 확인을 가린다(2026-10-23 실측).
    lower = Locator(text="세무대리인 전용 화면입니다")
    upper = Locator(text="세무대리인 전용 화면입니다")
    popups.handle(Page(boxes=[lower, upper]), rounds=1, wait=0)
    assert lower.clicks == [] and upper.clicks[-1] == "click"


def test_notice_redrawn_while_clicking_is_found_again_next_round():
    # 로그인 직후 알림이 누르는 순간 다시 그려져 [취소] 클릭이 30초 막히고 로그인이 실패했다(2026-10-29 실측).
    # 짧게 누르고, 실패하면 다음 차례에 새 알림을 다시 찾는다.
    class Redrawn(Locator):
        def click(self, **kwargs):
            assert kwargs.get("timeout", 30000) <= 3000
            raise TimeoutError("element was detached from the DOM")

    stale = Redrawn(text="화면축소 안내")
    fresh = Locator(text="화면축소 안내")

    class Swap(Page):
        def locator(self, selector):
            found = super().locator(selector)
            if selector == popups._BOX and stale.clicks:
                self.boxes = [fresh]
                found = Locator(self.boxes)
            return found

    page = Swap(boxes=[stale])
    assert popups.handle(page, rounds=2, wait=0) == ["cancel: 화면축소 안내"]
    assert fresh.clicks[-1] == "click"


def test_busy_notice_confirm_clicks_the_top_box(monkeypatch):
    clicked = []

    class Box:
        def __init__(self, name):
            self.name = name

        def locator(self, selector):
            return self

        @property
        def first(self):
            return self

        def click(self, **kwargs):
            clicked.append(self.name)

    class Boxes:
        def filter(self, has_text):
            return self

        @property
        def first(self):
            return Box("lower")

        @property
        def last(self):
            return Box("upper")

    class Screen:
        def locator(self, selector):
            return Boxes()

    monkeypatch.setattr(popups, "visible_messages", lambda page: [conversion.BUSY_NOTICE] * 2)
    assert conversion._confirm_notice(Screen(), conversion.BUSY_NOTICE)
    assert clicked == ["upper"]


def test_pending_list_retries_after_validation_busy_notice(monkeypatch):
    page = Page(visible=["제출하러 가기"])
    clicks = []
    page.get_by_text = lambda text, exact=False: SimpleClick(clicks)
    monkeypatch.setattr(conversion, "_confirm_notice", lambda p, text: len(clicks) == 1 and text == conversion.PENDING_BUSY_NOTICE)
    monkeypatch.setattr(conversion, "_pending_rows", lambda p: ["row"] if len(clicks) >= 2 else [])
    monkeypatch.setattr(conversion.time, "sleep", lambda s: None)
    conversion._open_pending(page, timeout=1)
    assert len(clicks) == 2


def test_pending_list_gives_up_when_busy_never_clears(monkeypatch):
    clicks = []
    page = Page()
    page.get_by_text = lambda text, exact=False: SimpleClick(clicks)
    monkeypatch.setattr(conversion, "_confirm_notice", lambda p, text: True)
    monkeypatch.setattr(conversion, "_pending_rows", lambda p: [])
    monkeypatch.setattr(conversion.time, "sleep", lambda s: None)
    with pytest.raises(TimeoutError):
        conversion._open_pending(page, attempts=3, timeout=1)
    assert len(clicks) == 3



def test_pending_list_stops_on_content_warning_dialog_without_pressing_it(monkeypatch):
    # [취소]가 「그대로 제출」로 이어지는 확인 창이라 어느 버튼도 누르지 않는다(2026-10-27 실측).
    clicks = []
    page = Page()
    page.get_by_text = lambda text, exact=False: SimpleClick(clicks)
    warning = ("내용검증 결과, 오류는 아니지만 확인이 필요한 (경고/안내) 메시지가 있습니다. "
               "그대로 신고서를 제출하려면 [취소] 버튼을 선택하세요.")
    monkeypatch.setattr(conversion, "_all_text", lambda p: warning)
    monkeypatch.setattr(conversion, "_confirm_notice", lambda p, text: pytest.fail("알림을 누르면 안 됨"))
    monkeypatch.setattr(conversion, "_read_content_warnings",
                        lambda p: ["[안내] 신고서재제출여부: 해당 과세기간에 이미 제출된 신고서가 있습니다."])
    with pytest.raises(RuntimeError, match=r"^경고 확인 필요: \[안내\] 신고서재제출여부: 해당 과세기간에 이미 제출"):
        conversion._open_pending(page, timeout=1)
    assert len(clicks) == 1  # 「제출하러 가기」 한 번뿐
    monkeypatch.setattr(conversion, "_read_content_warnings", lambda p: [])
    with pytest.raises(RuntimeError, match="경고 내용을 읽지 못했습니다. 제출하지 않고 멈췄습니다"):
        conversion._open_pending(page, timeout=1)


class _Button:
    def __init__(self, value, pressed):
        self.value, self.pressed = value, pressed

    def count(self):
        return 1

    @property
    def first(self):
        return self

    def get_attribute(self, name):
        return self.value

    def click(self, **kwargs):
        self.pressed.append(self.value)


class _Dialog:
    def __init__(self, button):
        self.button = button

    def filter(self, **kwargs):
        return self

    @property
    def last(self):
        return self

    def locator(self, selector):
        return self.button


@pytest.mark.parametrize("value", ["취소", "닫기", None])
def test_warning_reader_presses_only_a_confirm_button_labelled_confirm(value):
    pressed = []
    dialog = _Dialog(_Button(value, pressed))
    page = types.SimpleNamespace(locator=lambda selector: dialog)
    assert conversion._read_content_warnings(page, timeout=0.1) == []
    assert pressed == []  # 「확인」이 아니면 아무것도 누르지 않는다

class SimpleClick:
    def __init__(self, clicks):
        self.clicks = clicks

    def filter(self, **kwargs):
        return self

    @property
    def first(self):
        return self

    def click(self, **kwargs):
        self.clicks.append(True)


def test_wait_until_stops_as_soon_as_the_condition_holds():
    calls = []

    def check():
        calls.append(1)
        return len(calls) >= 2

    conversion._wait_until(check, 5, "시험", step=0.01)
    assert len(calls) == 2
    with pytest.raises(TimeoutError, match="시험 화면을 기다리다 멈췄습니다"):
        conversion._wait_until(lambda: False, 0.05, "시험", step=0.01)


UPLOAD = Path("20261224G101500.01")
# 누른 뒤 보낸 요청의 답이 왔고 더 기다리는 것이 없다
REQUESTS = types.SimpleNamespace(idle=lambda: True, answered=True, mark=lambda: None, note=lambda: "")


def watch(before: str) -> conversion._Validation:
    return conversion._Validation(UPLOAD, 5, before, REQUESTS)


def looks(seen, *bodies, times=conversion.STABLE_POLLS):
    """본문을 차례로 보여 주고(마지막은 times번) 마지막 판정을 돌려준다."""
    result = None
    for text in [*bodies, *[bodies[-1]] * (times - 1)]:
        result = seen.look(Page(body=text))
    return result


def test_validation_start_recognises_notice_or_progress_but_not_a_ticking_clock():
    stale = body("앞파일.01")
    seen = watch(stale)
    assert looks(seen, body("앞파일.01", clock="29:31")) is None and not seen.started  # 시계만 바뀐 화면은 시작이 아니다
    looks(seen, body("앞파일.01", state="progress"))
    assert seen.started
    seen = watch("")
    notice = Locator(text="이미 검증이 완료된 자료입니다. 다시 하시겠습니까?")
    assert seen.look(Page(boxes=[notice])) is None and seen.started and notice.clicks[-1] == "click"


def test_validation_finishes_only_after_progress_text_is_gone_and_the_result_is_ours():
    done = body(UPLOAD.name)
    assert looks(watch(""), body(UPLOAD.name, state="progress")) is None
    assert looks(watch(""), done + "변환파일 검증 중입니다") is None  # 진행 모달
    assert looks(watch(body()), done).name == UPLOAD.name
    assert looks(watch(body()), done, times=2) is None  # 그려지는 중일 수 있어 잠깐 이어질 때까지 본다


def test_format_error_is_reported_only_for_the_uploaded_file():
    failed = body(UPLOAD.name, bad=8, state="fail")
    assert looks(watch(body()), failed).format_failed
    stale = body("20261224G101000.01", 33, bad=8, state="fail")  # 앞 건의 오류 결과(2026-12-24 나 사건)
    assert looks(watch(body()), stale) is None
    assert looks(watch(stale), body("20261224G101000.01", 33, bad=8, state="fail", clock="29:01")) is None


def test_receipt_wait_signs_a_certificate_window_without_asking(monkeypatch):
    events = []
    states = iter(["cert", "none", "receipt"])
    current = {"state": next(states)}

    def visible(page, text):
        return current["state"] == "receipt" and text == "접수 되었습니다"

    monkeypatch.setattr(conversion, "_visible", visible)
    monkeypatch.setattr(conversion.login_module, "_cert_password",
                        lambda page: object() if current["state"] == "cert" else None)
    monkeypatch.setattr(conversion.credentials, "load", lambda: ("id", "secret"))

    def sign(page, password, purpose="login"):
        events.append(("sign", password, purpose))
        current["state"] = next(states)

    def closed(page):
        events.append("closed")
        current["state"] = next(states)

    monkeypatch.setattr(conversion.login_module, "_sign", sign)
    monkeypatch.setattr(conversion.login_module, "_wait_cert_closed", closed)
    monkeypatch.setattr(conversion.time, "sleep", lambda s: None)
    conversion._wait_receipt(Page(), timeout=5)
    # 접수 대기 중 서명창은 제출 전자서명으로 서명한다(사용자 확인 블록 밖이면 _sign이 막는다).
    assert events == [("sign", "secret", "submit"), "closed"]


def test_receipt_wait_gives_up_with_a_hint(monkeypatch):
    monkeypatch.setattr(conversion, "_visible", lambda page, text: False)
    monkeypatch.setattr(conversion.login_module, "_cert_password", lambda page: None)
    monkeypatch.setattr(conversion.time, "sleep", lambda s: None)
    with pytest.raises(TimeoutError, match="신고내역 조회에서 접수 여부"):
        conversion._wait_receipt(Page(), timeout=0.01)


def test_run_validation_clicks_once_while_in_progress_and_confirms_the_busy_notice(monkeypatch):
    busy = Locator(text="전자파일 형식검증이 진행중입니다.")

    class Screen(Page):
        def __init__(self):
            super().__init__(boxes=[busy])
            self.clicks = 0
            self.polls = 0

        def get_by_text(self, text, exact=False):
            if text == "파일검증하기":
                self.clicks += 1
                return Locator([1])
            return super().get_by_text(text, exact)

        def locator(self, selector):
            if selector == conversion._CONFIRM:  # 알림의 확인 버튼
                busy.clicks.append(selector)
                return Locator()
            if selector == popups._BOX:  # 확인을 누르면 알림이 닫힌다
                return Locator([] if conversion._CONFIRM in busy.clicks else [busy])
            if selector == "body":
                self.polls += 1
                if self.polls > 6:  # 진행이 끝나고 새 결과가 보인다
                    return Locator(text=body(UPLOAD.name))
                return Locator(text=body("앞파일.01", state="progress"))
            return super().locator(selector)

    screen = Screen()
    monkeypatch.setattr(conversion.time, "sleep", lambda s: None)
    result = conversion._run_validation(screen, UPLOAD, 5, REQUESTS, finish_timeout=5)
    assert result.name == UPLOAD.name
    assert screen.clicks == 1 and conversion._CONFIRM in busy.clicks
