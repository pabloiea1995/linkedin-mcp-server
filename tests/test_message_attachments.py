"""Browser-free checks of message attachment paths."""

from linkedin_mcp_server.linkedin.message_attachments import (
    MAX_BYTES,
    invalid_attachments_reason,
)


def test_no_attachments_is_valid():
    assert invalid_attachments_reason(None) is None
    assert invalid_attachments_reason([]) is None


def test_accepted_files_pass(tmp_path):
    pdf = tmp_path / "propuesta.pdf"
    pdf.write_bytes(b"%PDF-1.1")
    image = tmp_path / "foto.PNG"
    image.write_bytes(b"png")
    assert invalid_attachments_reason([str(pdf), str(image)]) is None


def test_relative_missing_empty_and_unsupported_are_refused(tmp_path):
    assert "absolute" in invalid_attachments_reason(["propuesta.pdf"])
    assert "not found" in invalid_attachments_reason([str(tmp_path / "x.pdf")])
    empty = tmp_path / "vacio.pdf"
    empty.write_bytes(b"")
    assert "empty" in invalid_attachments_reason([str(empty)])
    script = tmp_path / "run.sh"
    script.write_bytes(b"echo")
    assert "does not accept" in invalid_attachments_reason([str(script)])


def test_size_count_and_duplicate_names_are_refused(tmp_path):
    big = tmp_path / "grande.pdf"
    with big.open("wb") as handle:
        handle.truncate(MAX_BYTES + 1)
    assert "20 MB" in invalid_attachments_reason([str(big)])
    one = tmp_path / "a" / "doc.pdf"
    two = tmp_path / "b" / "doc.pdf"
    for path in (one, two):
        path.parent.mkdir()
        path.write_bytes(b"x")
    assert "twice" in invalid_attachments_reason([str(one), str(two)])
    many = []
    for index in range(11):
        path = tmp_path / f"f{index}.txt"
        path.write_bytes(b"x")
        many.append(str(path))
    assert "At most" in invalid_attachments_reason(many)
