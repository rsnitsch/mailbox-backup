#!/usr/bin/env python3
import email
from collections.abc import Callable

import pytest

import mailbox_backup as mb


@pytest.mark.parametrize(
    ("encoded", "expected"),
    [
        ("INBOX", "INBOX"),
        ("Entw&APw-rfe", "Entwürfe"),
        ("Gel&APY-schte Elemente", "Gelöschte Elemente"),
        ("R&-D &- Sales", "R&D & Sales"),
        ("Invalid&!!!-", "Invalid&!!!-"),
    ],
)
def test_decode_mutf7(encoded: str, expected: str) -> None:
    assert mb.decode_mutf7(encoded) == expected


def test_decode_mime_words() -> None:
    assert mb.decode_mime_words("=?UTF-8?Q?Gr=C3=BC=C3=9Fe?=") == "Grüße"
    assert mb.decode_mime_words("=?UTF-8?B?VGVzdCDwn5iA?=") == "Test 😀"
    assert mb.decode_mime_words(None, fallback="no_subject") == "no_subject"
    assert mb.decode_mime_words("   ", fallback="no_subject") == "no_subject"


def test_extract_address() -> None:
    assert mb.extract_address("Max Mustermann <max@example.com>") == "max@example.com"
    assert mb.extract_address("=?UTF-8?Q?M=C3=BCller?= <m@example.com>") == "m@example.com"
    assert mb.extract_address("plain@example.com") == "plain@example.com"
    assert mb.extract_address(None) == "unknown"


def test_extract_message_datetime_sources(make_email: Callable[..., bytes]) -> None:
    # Standard Date header
    msg_date = email.message_from_bytes(make_email(date="Mon, 21 Apr 2025 11:01:15 +0200"))
    dt = mb.extract_message_datetime(msg_date, "1")
    assert dt is not None
    assert (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second) == (2025, 4, 21, 11, 1, 15)

    # Fallback to Resent-Date
    msg_resent = email.message_from_bytes(
        make_email(
            date=None,
            extra_headers=[("Resent-Date", "Tue, 22 Apr 2025 08:30:00 +0000")],
        )
    )
    dt_resent = mb.extract_message_datetime(msg_resent, "2")
    assert dt_resent is not None
    assert (dt_resent.year, dt_resent.month, dt_resent.day) == (2025, 4, 22)

    # Fallback to newest Received header (e.g. automated mail without Date header)
    msg_received = email.message_from_bytes(
        make_email(
            date=None,
            extra_headers=[
                (
                    "Received",
                    "from mail.example.com by mx.example.net; Mon, 21 Apr 2025 11:01:15 +0200 (CEST)",
                ),
                (
                    "Received",
                    "from internal by mail.example.com; Mon, 21 Apr 2025 09:00:00 +0000 (UTC)",
                ),
            ],
        )
    )
    dt_received = mb.extract_message_datetime(msg_received, "3")
    assert dt_received is not None
    assert (dt_received.hour, dt_received.minute, dt_received.second) == (11, 1, 15)

    # No parseable date at all
    msg_none = email.message_from_bytes(make_email(date=None))
    assert mb.extract_message_datetime(msg_none, "4") is None


def test_parse_folder_list() -> None:
    raw = [
        b'(\\HasNoChildren) "/" "INBOX"',
        b'(\\HasChildren) "." "INBOX.Archive"',
        b"(\\Noselect) NIL UnquotedFolder",
    ]
    assert mb.parse_folder_list(raw) == [
        ("/", "INBOX"),
        (".", "INBOX.Archive"),
        ("/", "UnquotedFolder"),
    ]


def test_parse_folder_list_literals() -> None:
    assert mb.parse_folder_list(
        [
            (b'() "." {12}', b"Team.Archive"),
            b"",
            (b"() NIL {7}", b'A "B"\\C'),
            b"",
            b'() "/" INBOX',
        ]
    ) == [
        (".", "Team.Archive"),
        ("/", r"A \"B\"\\C"),
        ("/", "INBOX"),
    ]
    assert mb.parse_folder_list([None]) == []
