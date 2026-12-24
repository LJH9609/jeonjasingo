import pytest

from hometax import conversion
from hometax.conversion import TAXES, check_file, tax_name, transfer_kind


def header(form: str, kind: str = "03") -> bytes:
    return f"01{form}{'1' * 13}01".encode("ascii") + f"22{kind}".encode("ascii") + b"1" * 20


def test_tax_names_and_aliases():
    assert tax_name("gift") == "증여세" and tax_name("양도소득세") == "양도소득세"
    assert set(TAXES) == {"양도소득세", "증여세", "상속세"}
    with pytest.raises(ValueError):
        tax_name("부가가치세")


def test_file_must_match_the_chosen_tax(tmp_path):
    gift = tmp_path / "증여.01"
    gift.write_bytes(header("G101500", "01"))  # 증여세는 이 자리가 상세코드다(01 정기, 03 기한후는 받지 않는다)
    check_file("증여세", gift)
    with pytest.raises(RuntimeError, match="양도소득세 신고 파일이 아닙니다"):
        check_file("양도소득세", gift)
    with pytest.raises(RuntimeError, match="상속세 신고 파일이 아닙니다"):  # 상속세도 서식코드(G1010)를 대조한다(2026-12-23)
        check_file("상속세", gift)


@pytest.mark.parametrize("code, kind", [("03", "예정신고"), ("01", "확정신고"), ("99", "")])
def test_transfer_kind_reads_the_report_code(tmp_path, code, kind):
    transfer = tmp_path / "양도.01"
    transfer.write_bytes(header("C116300", code))
    assert transfer_kind(transfer) == kind


def amount_record(form: str, spans: dict[tuple[int, int], int], length: int) -> bytes:
    record = bytearray(b"03" + form.encode("ascii") + b"0" * (length - 2 - len(form)))
    for (start, end), value in spans.items():
        record[start:end] = str(value).rjust(end - start, "0").encode("ascii")
    return bytes(record)


def test_gift_and_inheritance_amounts_come_from_record_03(tmp_path):
    from hometax.amounts import file_amounts
    gift = tmp_path / "증여.01"
    gift.write_bytes(b"01G101500\r\n" + amount_record(
        "G101500", {(178, 191): 10_000_000, (196, 209): 1_000_000, (209, 222): 300_000}, 550) + b"\r\n")
    assert file_amounts("증여세", gift) == {"tax_base": 10_000_000, "computed_tax": 1_000_000, "surcharge": 300_000}
    inherit = tmp_path / "상속.01"
    inherit.write_bytes(amount_record("G101000", {(51, 65): 500_000_000, (70, 84): 90_000_000}, 700))
    assert file_amounts("상속세", inherit) == {"tax_base": 500_000_000, "computed_tax": 90_000_000, "surcharge": 0}
    assert file_amounts("상속세", gift) is None


def test_transfer_amounts_come_from_the_total_row(tmp_path):
    from hometax.amounts import file_amounts

    def row(area: str, rate: str, base: int, computed: int) -> bytes:
        return amount_record("C116300" + area + rate, {(51, 64): base, (69, 82): computed}, 417)

    transfer = tmp_path / "양도.01"
    rows = [b"01C116300", row("1", "10", 5, 1), row("Z", "00", 164_700_000, 42_646_000), row("Z", "98", 0, 0)]
    transfer.write_bytes(b"\r\n".join(rows) + b"\r\n")
    assert file_amounts("양도소득세", transfer) == {
        "tax_base": 164_700_000, "computed_tax": 42_646_000, "surcharge": 0}


def test_transfer_installment_is_read_from_the_total_row(tmp_path):
    from hometax.amounts import installment as transfer_installment

    def row(area: str, rate: str, split: int) -> bytes:
        return amount_record("C116300" + area + rate, {(199, 212): split}, 450)

    transfer = tmp_path / "양도.01"
    transfer.write_bytes(b"\r\n".join([b"01C116300", row("1", "10", 7), row("Z", "00", 12_345_678)]) + b"\r\n")
    assert transfer_installment(transfer) == 12_345_678
    transfer.write_bytes(b"01G101500\r\n")
    assert transfer_installment(transfer) is None


def test_gift_installment_is_read_from_record_03(tmp_path):
    # 2026-10-30 증여세 분납 신고: 03 레코드 분납_금액 429~441바이트(양도석사 gift_filing L03, 실제 파일 대조).
    from hometax.amounts import installment
    gift = tmp_path / "증여.01"
    gift.write_bytes(b"01G101500\r\n" + amount_record("G101500", {(428, 441): 14_550_000}, 550) + b"\r\n")
    assert installment(gift) == 14_550_000
    gift.write_bytes(b"01G101500\r\n" + amount_record("G101500", {(428, 441): 0}, 550) + b"\r\n")
    assert installment(gift) == 0
    estate = tmp_path / "상속.01"
    estate.write_bytes(amount_record("G101000", {}, 700))
    assert installment(estate) is None


def test_expired_session_logs_in_again_once(monkeypatch):
    # 2026-11-05 실측: 머리글의 「로그아웃」만 보고 「이미 로그인」으로 넘어갔는데 메뉴가 로그인 화면이었다.
    logins, tries = [], []
    monkeypatch.setattr(conversion, "login", lambda: logins.append(1) or ("이미 로그인되어 있습니다." if len(logins) == 1 else "로그인했습니다."))

    def action():
        tries.append(1)
        if len(tries) == 1:
            raise conversion.SessionExpired("홈택스 로그인이 끊겨 있습니다.")
        return "열림"

    assert conversion._with_relogin(action) == "열림"
    assert len(logins) == 2 and len(tries) == 2


def test_session_that_stays_expired_stops_after_one_retry(monkeypatch):
    monkeypatch.setattr(conversion, "login", lambda: "로그인했습니다.")
    tries = []

    def action():
        tries.append(1)
        raise conversion.SessionExpired("홈택스 로그인이 끊겨 있습니다.")

    with pytest.raises(conversion.SessionExpired):
        conversion._with_relogin(action)
    assert len(tries) == 2


def test_menu_that_shows_the_login_page_reports_a_dropped_login(monkeypatch):
    class Page:
        def goto(self, url):
            pass
    monkeypatch.setattr(conversion.popups, "handle", lambda page, **kw: None)
    monkeypatch.setattr(conversion.login_module, "on_login_page", lambda page: True)
    with pytest.raises(conversion.SessionExpired):
        conversion._open_menu(Page(), "증여세")


def test_receipt_refetch_logs_in_again_when_the_login_dropped(monkeypatch, tmp_path):
    from contextlib import contextmanager, nullcontext

    class Page:
        def goto(self, url):
            pass

    @contextmanager
    def page():
        yield Page()

    shown = iter([True, False])  # 첫 번째는 로그인 화면, 다시 로그인한 뒤에는 메뉴
    logins = []
    monkeypatch.setattr(conversion.checkpoint, "locked", nullcontext)
    monkeypatch.setattr(conversion, "hometax_page", page)
    monkeypatch.setattr(conversion.popups, "handle", lambda page, **kw: None)
    monkeypatch.setattr(conversion.login_module, "on_login_page", lambda page: next(shown))
    monkeypatch.setattr(conversion, "login", lambda: logins.append(1) or "로그인했습니다.")
    monkeypatch.setattr(conversion, "_save_receipts", lambda *a: {"receipt": "접수증.pdf"})
    assert conversion.fetch_receipts("R-1", tmp_path) == {"receipt": "접수증.pdf"}
    assert len(logins) == 2
