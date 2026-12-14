"""위택스 Playwright 직접 실행(launch_persistent_context) 및 Python 실행 경로 단위 시험."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from wetax import browser as wetax_browser


def test_launch_context_blocks_headless(tmp_path):
    with pytest.raises(ValueError, match="헤드리스"):
        wetax_browser.launch_context(object(), profile=tmp_path / "wetax-chrome", headless=True)


def test_launch_context_uses_channel_chrome_without_debug_port(tmp_path):
    calls = []

    class FakeChromium:
        def launch_persistent_context(self, user_data_dir, **kwargs):
            calls.append((user_data_dir, kwargs))
            return "ctx"

    profile = tmp_path / "wetax-chrome"
    ctx = wetax_browser.launch_context(SimpleNamespace(chromium=FakeChromium()), profile=profile)
    assert ctx == "ctx"
    assert profile.is_dir()
    assert len(calls) == 1
    user_data_dir, kwargs = calls[0]
    assert user_data_dir == str(profile)
    assert kwargs["channel"] == "chrome"
    assert kwargs["headless"] is False
    assert kwargs["no_viewport"] is True
    assert not any("--remote-debugging-port" in arg for arg in kwargs["args"])


def test_launch_context_reports_clear_message_when_profile_locked(tmp_path):
    class LockedChromium:
        def launch_persistent_context(self, user_data_dir, **kwargs):
            raise RuntimeError("Failed to create ProcessSingleton for user data directory")

    with pytest.raises(RuntimeError, match="이미 사용 중"):
        wetax_browser.launch_context(SimpleNamespace(chromium=LockedChromium()), profile=tmp_path / "wetax-chrome")


def test_wetax_page_selects_wetax_tab_and_always_closes_context(tmp_path, monkeypatch):
    closed = []
    other = SimpleNamespace(url="about:blank")
    wetax_tab = SimpleNamespace(url="https://www.wetax.go.kr/login.do")

    class FakeContext:
        pages = [other, wetax_tab]

        def close(self):
            closed.append(True)

    class FakePlaywrightCM:
        def __enter__(self):
            return SimpleNamespace(
                chromium=SimpleNamespace(launch_persistent_context=lambda *a, **kw: FakeContext())
            )

        def __exit__(self, *args):
            return False

    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=lambda: FakePlaywrightCM()))
    with pytest.raises(RuntimeError, match="boom"):
        with wetax_browser.wetax_page(profile=tmp_path / "wetax-chrome") as page:
            assert page is wetax_tab
            raise RuntimeError("boom")
    assert closed == [True]


def test_resolve_python_picks_candidate_with_pywinauto_on_windows(monkeypatch):
    wetax_browser.resolve_python.cache_clear()
    monkeypatch.setattr(wetax_browser, "_is_windows", lambda: True)
    monkeypatch.setattr(wetax_browser, "_has_local_modules", lambda mods: False)
    monkeypatch.setattr(wetax_browser, "_python_candidates", lambda: [["py", "-3.12"], ["py", "-3"]])

    probed = []

    def fake_probe(cmd, mods):
        probed.append((cmd, mods))
        if cmd == ["py", "-3.12"]:
            return r"C:\Program Files\Python312\python.exe"
        return None

    monkeypatch.setattr(wetax_browser, "_probe_python", fake_probe)
    resolved = wetax_browser.resolve_python(sys.executable)
    assert resolved == r"C:\Program Files\Python312\python.exe"
    assert probed[0][0] == ["py", "-3.12"]
    wetax_browser.resolve_python.cache_clear()


def test_reexec_respects_guard_env(monkeypatch):
    monkeypatch.setattr(wetax_browser, "_is_windows", lambda: True)
    monkeypatch.setenv("WETAX_NO_REEXEC", "1")
    assert wetax_browser.reexec_if_needed("wetax.login", ["login"]) is None
