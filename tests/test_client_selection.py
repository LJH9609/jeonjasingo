import json
import subprocess
import sys
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from hometax import clients, credentials
from submit_ui.clients import ClientsDialog


@pytest.fixture
def dialog():
    app = QApplication.instance() or QApplication([])
    window = ClientsDialog(erp=True)
    window.display({"status": "ok", "scope": "bookkeeping",
                    "result": [{"name": "가상 갑"}, {"name": "가상 을"}]})
    yield window
    window.close()
    app.processEvents()


def test_only_checked_at_send_time(dialog):
    assert not dialog.send.isEnabled()
    for row in (0, 1):
        dialog.table.item(row, 0).setCheckState(Qt.CheckState.Checked)
    dialog.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    dialog.send.click()
    assert dialog.result_data == {"status": "selected", "scope": "bookkeeping",
                                  "result": [{"name": "가상 을"}]}
    assert not dialog.rows and not dialog.table.rowCount()


@pytest.mark.parametrize("action", ["uncheck", "switch", "failed", "empty", "cancel", "repeat"])
def test_no_previous_customer(dialog, action):
    item = dialog.table.item(0, 0)
    item.setCheckState(Qt.CheckState.Checked)
    assert dialog.send.isEnabled()
    if action == "switch":
        dialog.scope.setCurrentIndex(1)
        dialog.display({"scope": "bookkeeping", "status": "ok", "result": [{"name": "가상 갑"}]})
    elif action == "uncheck":
        item.setCheckState(Qt.CheckState.Unchecked)
    elif action == "cancel":
        dialog.reject()
    elif action == "repeat":
        dialog.display({"scope": "bookkeeping", "status": "ok", "result": [{"name": "새 목록"}]})
    else:
        dialog.display({"scope": "bookkeeping", "status": action})
    assert not dialog.send.isEnabled()
    dialog.transfer()
    assert dialog.result_data == {"status": "cancelled"}


def test_no_unselected_bulk_pipe():
    for op in ("clients", "client_business"):
        data = json.dumps({"operation": op, "scope": "filing"}).encode()
        result = subprocess.run([sys.executable, "-m", "hometax.clients"],
                                input=data, capture_output=True)
        assert json.loads(result.stdout) == {"status": "invalid_input"}
        assert not result.stderr


def test_vault_only_never_falls_back(monkeypatch):
    monkeypatch.setattr(credentials, "open_vault", lambda: None)
    legacy = Mock()
    monkeypatch.setattr(credentials, "_load_from_legacy", legacy)
    with pytest.raises(credentials.NeedLoginError):
        credentials.load(vault_only=True)
    legacy.assert_not_called()


@pytest.mark.parametrize("scope", clients.TITLES)
def test_only_exact_query_clicked(scope):
    page = Mock(url="https://www.hometax.go.kr/")
    page.locator.return_value.count.return_value = 0
    main = page.get_by_role.return_value
    main.locator.return_value.element_handles.return_value = []
    clients._navigate(page, scope)
    page.get_by_text.assert_called_once_with(clients.TITLES[scope], exact=True)
    main.get_by_role.assert_called_with("button", name="조회", exact=True)
    main.get_by_role.return_value.click.assert_called_once()
