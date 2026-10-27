from pathlib import Path

import pytest

from wetax.filing import check_file


def sample() -> bytes:
    return b"\r\n".join(prefix.ljust(size, b" ") for prefix, size in (
        (b"01C116300", 161), (b"02C116300", 962),
        (b"03C116300", 250), (b"03C116300", 250),
    )) + b"\r\n"


def test_reads_without_rewriting_and_detects_external_edit(tmp_path):
    path = tmp_path / "가상.Y13"
    raw = sample()
    path.write_bytes(raw)
    filing = check_file(path)
    assert filing.path == path.resolve() and filing.records == 4
    filing.verify_unchanged()
    assert path.read_bytes() == raw
    path.write_bytes(raw.replace(b" ", b"0", 1))
    with pytest.raises(ValueError, match="변경"):
        filing.verify_unchanged()


@pytest.mark.parametrize("name,raw", [
    ("국세.01", sample()), ("국세.Y13", sample().replace(b"02C116300", b"02G101500")),
    ("빈파일.Y13", b""), ("여러명.Y13", sample() + sample()),
    ("길이.Y13", sample().replace(b"01C116300", b"01C1163000")),
    ("인코딩.Y13", sample().replace(b" ", b"\xff", 1)),
])
def test_rejects_wrong_tax_truncation_multiple_taxpayers_and_encoding(tmp_path, name, raw):
    path = tmp_path / name
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        check_file(path)


def test_missing_file_does_not_create_file(tmp_path):
    path = tmp_path / "missing.Y13"
    with pytest.raises(FileNotFoundError):
        check_file(path)
    assert not Path(path).exists()
