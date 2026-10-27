"""일괄 신고: 위택스 제출 → 홈택스 신고 → 위택스 납부서 순서(2026-10-23 사용자 지시)."""
from pathlib import Path

import pytest

from hometax import batch


def files(tmp_path):
    made = {}
    for name, body in {"gift.01": b"01G101500", "transfer.01": b"01C116300", "local.Y13": b"01C116300"}.items():
        made[name] = tmp_path / name
        made[name].write_bytes(body + b" " * 20)
    return made


def test_wetax_goes_first_and_tax_is_read_from_the_form(tmp_path):
    made = files(tmp_path)
    items = batch.plan([made["gift.01"], made["local.Y13"], made["transfer.01"]])
    assert [(Path(i.path).name, i.site, i.tax) for i in items] == [
        ("local.Y13", "wetax", "지방소득세"), ("gift.01", "hometax", "증여세"), ("transfer.01", "hometax", "양도소득세")]


@pytest.mark.parametrize("name,body", [("other.01", b"01Z999900"), ("note.txt", b"x")])
def test_unknown_files_stop_before_anything_is_submitted(tmp_path, name, body):
    (tmp_path / name).write_bytes(body + b" " * 20)
    with pytest.raises(ValueError):
        batch.plan([tmp_path / name])


def test_slip_is_fetched_after_hometax_and_only_for_confirmed_wetax(tmp_path, monkeypatch):
    made = files(tmp_path)
    other = tmp_path / "other.Y13"
    other.write_bytes(b"01C116300" + b" " * 20)
    calls = []

    def fake(args):
        where = {"wetax.conversion": 2, "hometax.conversion": 3, "wetax.slip": 1}[args[0]]
        calls.append((args[0], Path(args[where]).name))
        if args[0] == "wetax.conversion":
            return 0, {"status": "submitted" if "local" in args[2] else "submission_unknown"}, ""
        if args[0] == "hometax.conversion":
            return 0, {"receipt_no": "000", "receipt": "r.pdf", "payment": "p.pdf"}, ""
        return 0, {"status": "saved", "payment": "slip.pdf"}, ""

    monkeypatch.setattr(batch, "_run", fake)
    items = batch.run([made["transfer.01"], made["local.Y13"], other])
    assert calls == [("wetax.conversion", "local.Y13"), ("wetax.conversion", "other.Y13"),
                     ("hometax.conversion", "transfer.01"), ("wetax.slip", "local.Y13")]
    assert [i.status for i in items] == ["saved", "unknown", "saved"]
