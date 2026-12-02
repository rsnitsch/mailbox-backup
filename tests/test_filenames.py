#!/usr/bin/env python3
import argparse
import email
import logging
from collections.abc import Callable
from pathlib import Path

import pytest

import mailbox_backup as mb


def test_atomic_write_bytes_creates_overwrites_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "mail.eml"

    # Initial write
    mb.atomic_write_bytes(target, b"first version")
    assert target.read_bytes() == b"first version"
    assert list(tmp_path.glob(".tmp-*.part")) == []

    # Atomic overwrite
    mb.atomic_write_bytes(target, b"second version")
    assert target.read_bytes() == b"second version"
    assert list(tmp_path.glob(".tmp-*.part")) == []

    # Cleanup on failure leaves original file intact and removes temp file
    def fail_replace(src: object, dst: object) -> None:
        raise OSError("Simulated replace failure")

    monkeypatch.setattr(mb.os, "replace", fail_replace)
    with pytest.raises(OSError, match="Simulated replace failure"):
        mb.atomic_write_bytes(target, b"corrupted write")

    assert target.read_bytes() == b"second version"
    assert list(tmp_path.glob(".tmp-*.part")) == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\ufeffEtengo - Dev (w/m/d)", "Etengo - Dev (w_m_d)"),
        ('bad:name*with?"<>|chars', "bad_name_with_chars"),
        ("line1\r\nline2\t\x7fend", "line1 line2 end"),
        ("  ...leading and trailing...  ", "leading and trailing"),
        ("CON", "_CON"),
        ("nul", "_nul"),
        ("COM1", "_COM1"),
        ("   ...   ", "unnamed"),
        ("\ufeff\u200b", "unnamed"),
    ],
)
def test_sanitize_component(raw: str, expected: str) -> None:
    assert mb.sanitize_component(raw) == expected


def test_sanitize_component_max_len() -> None:
    assert mb.sanitize_component("abcdefghij", max_len=5) == "abcde"
    assert mb.sanitize_component("abcd.   ", max_len=5) == "abcd"


def test_truncate_utf8_bytes_multibyte_safe() -> None:
    text = "ÄÖÜ" * 50  # 2 bytes per char in UTF-8 -> 300 bytes
    truncated = mb.truncate_utf8_bytes(text, 20)
    assert len(truncated.encode("utf-8")) <= 20
    # Must decode cleanly without partial UTF-8 sequences
    assert truncated == truncated.encode("utf-8").decode("utf-8")


def test_resolve_unique_path_collisions(tmp_path: Path) -> None:
    p1 = mb.resolve_unique_path(tmp_path, "mail", ext=".eml")
    assert p1 == tmp_path / "mail.eml"
    p1.write_text("1", encoding="utf-8")

    # Existing file triggers -2 suffix
    p2 = mb.resolve_unique_path(tmp_path, "mail", ext=".eml")
    assert p2 == tmp_path / "mail-2.eml"
    p2.write_text("2", encoding="utf-8")

    p3 = mb.resolve_unique_path(tmp_path, "mail", ext=".eml")
    assert p3 == tmp_path / "mail-3.eml"

    # Passing current_path keeps the same path for in-place renames
    same = mb.resolve_unique_path(tmp_path, "mail", ext=".eml", current_path=p1)
    assert same == p1


def test_build_base_filename_and_missing_date_warning(
    make_email: Callable[..., bytes],
    caplog: pytest.LogCaptureFixture,
) -> None:
    args = argparse.Namespace(
        format=mb.DEFAULT_FILENAME_TEMPLATE,
        date_format=mb.DEFAULT_DATE_FORMAT,
        time_format=mb.DEFAULT_TIME_FORMAT,
    )

    msg = email.message_from_bytes(
        make_email(
            subject="\ufeffInvoice: 2025/04",
            sender="Billing <billing@example.com>",
            date="Mon, 21 Apr 2025 11:01:15 +0200",
        )
    )
    assert mb.build_base_filename(msg, "42", args) == "20250421-110115 Invoice_ 2025_04 (billing@example.com)"

    msg_no_date = email.message_from_bytes(make_email(subject="No Date", date=None))
    with caplog.at_level(logging.WARNING):
        result = mb.build_base_filename(msg_no_date, "99", args)
    assert result.startswith("00000000-000000 No Date")
    assert "UID 99" in caplog.text


def test_build_base_filename_invalid_placeholder(make_email: Callable[..., bytes]) -> None:
    args = argparse.Namespace(
        format="{date}_{nonexistent}",
        date_format=mb.DEFAULT_DATE_FORMAT,
        time_format=mb.DEFAULT_TIME_FORMAT,
    )
    msg = email.message_from_bytes(make_email())
    with pytest.raises(SystemExit) as exc_info:
        mb.build_base_filename(msg, "1", args)
    assert exc_info.value.code == 1
