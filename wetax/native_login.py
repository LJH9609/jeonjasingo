"""지방세 프로그램의 정상 UIA/WM_CHAR 인증 방식을 이용한다."""
import os


def find_window():
    if os.name != "nt":
        return None
    import win32gui
    found = []
    win32gui.EnumWindows(lambda h, _: found.append(h) if win32gui.IsWindowVisible(h)
                         and win32gui.GetWindowText(h) == "전자 서명 작성" else None, None)
    if len(found) > 1:
        raise RuntimeError("인증서 창이 여러 개여서 자동 로그인을 멈춥니다.")
    return found[0] if found else None


def controls(hwnd):
    from pywinauto.controls.uiawrapper import UIAWrapper
    from pywinauto.uia_element_info import UIAElementInfo
    root = UIAWrapper(UIAElementInfo(hwnd))
    kids = root.children()
    lists = [c for c in kids if c.friendly_class_name() == "ListBox"]
    if len(lists) != 1:
        raise RuntimeError("인증서 목록을 식별하지 못했습니다.")
    items = [c for c in lists[0].children() if c.friendly_class_name() == "ListItem"]
    buttons = [c for c in kids if c.friendly_class_name() == "Button" and c.window_text() == "확인"]
    if len(buttons) != 1:
        raise RuntimeError("인증서 확인 버튼을 식별하지 못했습니다.")
    return items, buttons[0]


def select_certificate(items, name, cert_index=None):
    texts = [" ".join([item.window_text()] + [c.window_text() for c in item.descendants()]) for item in items]
    matching = [item for item, text in zip(items, texts) if name and name in text]
    # CrossEX는 목록 내용의 접근성 텍스트를 비워 둔다. 참고 프로그램의
    # 순번 선택을 단일 인증서에만 허용하며 복수 목록에서는 임의 선택하지 않는다.
    if not matching and len(items) == 1 and not texts[0].strip() and name:
        matching = items
    if not matching and not name and cert_index is not None and 1 <= cert_index <= len(items):
        matching = [items[cert_index - 1]]
    if len(matching) != 1:
        raise RuntimeError("설정한 인증서 이름을 한 개로 확인하지 못했습니다.")
    matching[0].select()


def enter(hwnd, secret):
    import win32con
    import win32gui
    items, confirm = controls(hwnd)
    select_certificate(items, secret.certificate_name, cert_index=getattr(secret, "cert_index", None))
    edit = win32gui.GetDlgItem(hwnd, 4009)
    if not edit or win32gui.GetClassName(edit) != "Edit" or not win32gui.IsWindowVisible(edit):
        raise RuntimeError("인증서 암호 입력칸을 확인하지 못했습니다.")
    if win32gui.SendMessage(edit, win32con.WM_GETTEXTLENGTH, 0, 0):
        raise RuntimeError("인증서 암호가 이미 입력되어 있어 덮어쓰지 않습니다.")

    def _type_password(password: str) -> None:
        for char in password:
            win32gui.SendMessage(edit, win32con.WM_CHAR, ord(char), 0)
        if win32gui.SendMessage(edit, win32con.WM_GETTEXTLENGTH, 0, 0) != len(password):
            raise RuntimeError("인증서 암호 입력을 확인하지 못했습니다. 재입력하지 않습니다.")

    if hasattr(secret, "use_password") and callable(secret.use_password):
        secret.use_password(_type_password)
    else:
        _type_password(secret.password)
    confirm.invoke()
