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


def test_check_only_calls_prepare_and_never_submits(tmp_path, monkeypatch, capsys):
    made = files(tmp_path)
    calls = []

    def fake(args):
        calls.append(args)
        if args[0] == "wetax.conversion":
            return 0, {"status": "validated", "rows": [{"name": "가상", "payable": 1000}]}, ""
        if "gift" in args[3]:
            return 1, None, "검증 오류: 형식 1명, 내용 0명"
        return 0, {"rows": [{"name": "가상", "payable": 5000, "note": ""}]}, ""

    monkeypatch.setattr(batch, "_run", fake)
    assert batch.main(["--check", str(made["gift.01"]), str(made["local.Y13"]), str(made["transfer.01"])]) == 1
    # 제출·접수증·납부서 명령(run·submit·wetax.slip)은 한 번도 부르지 않는다.
    assert [a[:2] for a in calls] == [["wetax.conversion", "prepare"], ["hometax.conversion", "prepare"],
                                      ["hometax.conversion", "prepare"]]
    assert calls[0][-2:] == ["--browser", "chrome"]
    assert not any(word in a for a in calls for word in ("run", "submit", "wetax.slip"))
    out = capsys.readouterr().out
    assert '"check": true' in out and '"status": "checked"' in out and "검증 오류" in out


def test_warning_stop_is_its_own_status_not_a_failure(tmp_path, monkeypatch):
    from hometax import conversion
    assert batch.WARNING_PREFIX == conversion.WARNING_PREFIX
    made = files(tmp_path)
    message = conversion._warning_message(["[안내] 신고서재제출여부: 이미 제출된 신고서가 있습니다."])
    monkeypatch.setattr(batch, "_run", lambda args: (1, None, message))
    items = batch.check([made["transfer.01"]])
    assert items[0].status == "warning" and "신고서재제출여부" in items[0].message
    items = batch.run([made["gift.01"]])
    assert items[0].status == "warning"


def transfer_filing(path, name):
    """01 레코드 72~101바이트에 성명(CP949)을 둔 가상 양도소득세 신고 파일."""
    record = b"01C116300" + b"9001011234567" + b" " * 49 + name.encode("cp949").ljust(30) + b" " * 20
    path.write_bytes(record + b"\r\n")
    return path


def gift_filing(path, name):
    """02 레코드 23~52바이트에 수증자 성명을 둔 가상 증여세 신고 파일(01 레코드 성명은 세무대리인)."""
    path.write_bytes(b"01G101500" + b"9001011234567" + b" " * 36 + "대리인".encode("cp949").ljust(30) + b"\r\n"
                     + b"02G101500" + b"9001011234567" + name.encode("cp949").ljust(30) + b"1165010100\r\n")
    return path


def local_filing(path, name):
    """02 레코드 23~52바이트에 신고인 성명을 둔 가상 위택스 신고 파일(01 레코드 38바이트께는 세무대리인)."""
    path.write_bytes(b"01C116300" + b" " * 28 + "대리인".encode("cp949").ljust(30) + b"\r\n"
                     + b"02C116300" + b"9001011234567" + name.encode("cp949").ljust(30) + b"\r\n")
    return path


def pdf(path):
    path.write_bytes(b"%PDF")
    return path


def test_taxpayer_name_reads_transfer_gift_and_local_filings(tmp_path):
    assert batch.taxpayer_name(transfer_filing(tmp_path / "t.01", "가상일")) == "가상일"
    assert batch.taxpayer_name(gift_filing(tmp_path / "g.01", "가상이")) == "가상이"  # 01 레코드의 대리인이 아니다
    assert batch.taxpayer_name(local_filing(tmp_path / "l.Y13", "가상삼")) == "가상삼"


def test_taxpayer_name_stops_for_unsupported_or_blank_forms(tmp_path):
    estate = tmp_path / "estate.01"
    estate.write_bytes(b"01G101000" + b"9001011234567" + b"\r\n")
    with pytest.raises(ValueError, match="양도소득세·증여세"):
        batch.taxpayer_name(estate)
    with pytest.raises(ValueError, match="성명을 읽지 못했습니다"):
        batch.taxpayer_name(transfer_filing(tmp_path / "t.01", ""))


@pytest.mark.parametrize("name, owner, others, found", [
    ("가상일님_첨부서류.pdf", "가상일", [], ""),
    ("첨부서류.pdf", "가상일", ["가상이"], ""),
    ("20261030_155357.pdf", "가상일", ["가상이"], ""),
    ("가상이님_첨부서류.pdf", "가상일", [], "가상이"),  # 짝이 아닌 사람의 「○○○님」
    ("가상이 첨부서류.pdf", "가상일", ["가상이"], "가상이"),  # 다른 신고인 성명만 들어 있다
    ("가상일 가상이 첨부서류.pdf", "가상일", ["가상이"], ""),  # 신고인 성명이 있으면 짝이 맞다
])
def test_named_other_spots_another_persons_name_in_the_pdf_name(name, owner, others, found):
    assert batch.named_other(Path(name), owner, others) == found


def test_attachments_go_to_the_filing_they_are_paired_with(tmp_path):
    first = transfer_filing(tmp_path / "a.01", "가상일")
    second = gift_filing(tmp_path / "b.01", "가상일")  # 같은 사람의 다른 세목: 짝은 이름이 아니라 지정으로 정한다
    paper = pdf(tmp_path / "첨부서류.pdf")
    items = batch.plan([first, second], [(second, paper)])
    assert [(Path(i.path).name, i.attachments) for i in items] == [("a.01", []), ("b.01", [str(paper)])]


@pytest.mark.parametrize("case, message", [
    ("loose", "짝지어 줍니다"),
    ("absent", "이번 일괄 신고에 없습니다"),
    ("estate", "자동으로 내지 않습니다"),
    ("scan", "먼저 나눠야"),
    ("receipt", "접수증·납부서"),
    ("other", "파일 이름의 성명\\(가상이\\)"),
    ("twice", "두 신고에 짝지었습니다"),
])
def test_bad_attachment_pairs_stop_before_anything_is_submitted(tmp_path, monkeypatch, case, message):
    filing = transfer_filing(tmp_path / "a.01", "가상일")
    second = transfer_filing(tmp_path / "b.01", "가상이")
    estate = tmp_path / "e.01"
    estate.write_bytes(b"01G101000" + b"1" * 40 + b"\r\n")
    paper = pdf(tmp_path / "가상일님_첨부서류.pdf")
    paths, pairs = [filing, second, estate], [(filing, paper)]
    if case == "loose":
        paths.append(paper)
    elif case == "absent":
        pairs = [(transfer_filing(tmp_path / "c.01", "가상삼"), paper)]
    elif case == "estate":
        pairs = [(estate, paper)]
    elif case == "scan":
        pairs = [(filing, pdf(tmp_path / "20261030_155357.pdf"))]
    elif case == "receipt":
        pairs = [(filing, pdf(tmp_path / "가상일님 양도소득세 신고접수증.pdf"))]
    elif case == "other":
        pairs = [(filing, pdf(tmp_path / "가상이님_첨부서류.pdf"))]
    elif case == "twice":
        pairs = [(filing, paper), (second, paper)]
    monkeypatch.setattr(batch, "_run", lambda args: pytest.fail("짝이 틀리면 아무 명령도 부르지 않는다"))
    with pytest.raises(ValueError, match=message):
        batch.run(paths, pairs=pairs)


def test_main_reads_attach_pairs_and_checks_them_without_submitting(tmp_path, monkeypatch, capsys):
    filing = transfer_filing(tmp_path / "a.01", "가상일")
    paper = pdf(tmp_path / "첨부서류.pdf")
    calls = []

    def fake(args):
        calls.append(args)
        return 0, {"rows": [{"name": "가상일", "payable": 5000, "note": ""}]}, ""

    monkeypatch.setattr(batch, "_run", fake)
    assert batch.main(["--check", str(filing), "--attach", str(filing), str(paper)]) == 0
    out = capsys.readouterr().out
    assert "접수 뒤 첨부: 첨부서류.pdf" in out and [a[:2] for a in calls] == [["hometax.conversion", "prepare"]]
    assert batch.main([str(filing), "--attach", str(filing)]) == 2  # 짝이 반쪽이면 아무것도 하지 않는다
    assert len(calls) == 1


def test_pdfs_are_attachments_scans_or_refused_by_name(tmp_path):
    def kind(name):
        (tmp_path / name).write_bytes(b"%PDF")
        return batch.classify(tmp_path / name).site

    assert kind("가상이님_첨부서류.pdf") == "attach"
    assert kind("가상이님_첨부서류 (2).pdf") == "attach"
    assert kind("20261030_155357.pdf") == "scan"
    assert kind("가상이 신고서 및 증빙.pdf") == "scan"
    # 접수증·납부서는 이름에 신고인 성명이 있어 예전에는 첨부서류로 짝지어질 수 있었다(2026-10-30).
    for name in ("가상이님 증여세 신고서 접수증.pdf", "가상이님 증여세 납부서 (12월 31일까지 납부).pdf",
                 "가상이님_신고서.pdf", "가상이님_신고서 (2).pdf"):
        with pytest.raises(ValueError):
            kind(name)


def test_scans_are_never_passed_to_the_batch_unsplit(tmp_path, monkeypatch):
    filing = transfer_filing(tmp_path / "a.01", "가상일")
    scan = tmp_path / "20261030_155357.pdf"
    scan.write_bytes(b"%PDF")
    monkeypatch.setattr(batch, "_run", lambda args: pytest.fail("스캔이 있으면 아무 명령도 부르지 않는다"))
    with pytest.raises(ValueError, match="hometax.split"):
        batch.run([filing, scan])
    with pytest.raises(ValueError, match="먼저 나눠야"):
        batch.check([filing, scan])
    with pytest.raises(ValueError, match="먼저 나눠야"):
        batch.check([filing], [(filing, scan)])


def test_attachments_are_submitted_after_the_receipt_and_problems_are_flagged(tmp_path, monkeypatch):
    filing = transfer_filing(tmp_path / "a.01", "가상일")
    pdf = tmp_path / "가상일님_첨부서류.pdf"
    pdf.write_bytes(b"%PDF")
    calls = []

    def fake(args):
        calls.append(args)
        if args[0] == "hometax.conversion":
            return 0, {"receipt_no": "R-1", "receipt": "r.pdf", "payment": "p.pdf",
                       "payment_error": "분납이라 납부서가 2장이어야 하는데 1장만 받았습니다."}, ""
        return 1, None, "부속서류 조회 시간 초과"

    monkeypatch.setattr(batch, "_run", fake)
    item = batch.run([filing], pairs=[(filing, pdf)])[0]
    assert calls[1] == ["hometax.attach", "양도소득세", str(filing), str(pdf), "--receipt", "R-1"]
    assert item.status == "incomplete"
    assert "1장만" in item.message and "부속서류 조회 시간 초과" in item.message
    assert "payment_error" not in item.files


@pytest.mark.parametrize("flag", [[], ["--auto-submit"]])
def test_submit_button_is_left_to_the_user_unless_auto_submit_is_chosen(tmp_path, monkeypatch, flag):
    """기본은 두 사이트 모두 사용자가 제출 단추를 누른다(2026-12-11). --auto-submit일 때만 하위 명령에 넘긴다."""
    made = files(tmp_path)
    calls = []

    def fake(args):
        calls.append(args)
        if args[0] == "wetax.conversion":
            return 0, {"status": "submitted"}, ""
        if args[0] == "hometax.conversion":
            return 0, {"receipt_no": "000", "receipt": "r.pdf"}, ""
        return 0, {"status": "saved", "payment": "slip.pdf"}, ""

    monkeypatch.setattr(batch, "_run", fake)
    batch.main([str(made["transfer.01"]), str(made["local.Y13"]), *flag])
    runs = [a for a in calls if a[0] in ("wetax.conversion", "hometax.conversion")]
    assert len(runs) == 2
    assert all(("--auto-submit" in a) == bool(flag) for a in runs)


def test_rename_failure_marks_the_filing_incomplete_instead_of_done(tmp_path, monkeypatch):
    """접수증·납부서 이름을 바꾸지 못하면 「접수됨·후속 확인 필요」로 남긴다(docs/handoff-renamer.md)."""
    made = files(tmp_path)

    def fake(args):
        if args[0] == "wetax.conversion":
            return 0, {"status": "submitted"}, ""
        if args[0] == "hometax.conversion":
            return 0, {"receipt_no": "000", "receipt": "000.pdf", "rename_error": "접수증 000.pdf: 판별 실패"}, ""
        return 0, {"status": "saved", "payment": "slip.pdf", "rename_error": "납부서 slip.pdf: 판별 실패"}, ""

    monkeypatch.setattr(batch, "_run", fake)
    items = batch.run([made["transfer.01"], made["local.Y13"]])
    assert [i.status for i in items] == ["incomplete", "incomplete"]
    assert all("판별 실패" in i.message for i in items)
