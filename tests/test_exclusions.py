#!/usr/bin/env python3
import pytest

import mailbox_backup as mb


@pytest.mark.parametrize(
    ("folder", "delimiter", "patterns", "expected"),
    [
        ("Trash", "/", ["Trash"], True),
        ("Trash/Sub/Deep", "/", ["Trash"], True),
        ("Trash", "/", ["Trash/*"], False),
        ("Trash/Sub", "/", ["Trash/*"], True),
        ("INBOX.Trash.Old", ".", ["INBOX/Trash"], True),
        ("INBOX.Trash.Old", ".", ["*/Trash"], True),
        ("MySpamFolder/2025", "/", ["*Spam*"], True),
        ("INBOX", "/", ["Trash", "Spam"], False),
        ("trash", "/", ["Trash"], False),  # case-sensitive matching
    ],
)
def test_is_excluded(folder: str, delimiter: str, patterns: list[str], expected: bool) -> None:
    assert mb.is_excluded(folder, delimiter, patterns) is expected


@pytest.mark.parametrize(
    ("folder", "delimiter", "includes", "excludes", "expected"),
    [
        ("INBOX", "/", [], [], True),
        ("INBOX", "/", ["INBOX"], [], True),
        ("INBOX/Sub", "/", ["INBOX"], [], True),
        ("Sent", "/", ["INBOX"], [], False),
        ("Archive/2025", "/", ["Archive"], ["Archive/2020"], True),
        ("Archive/2020/Q1", "/", ["Archive"], ["Archive/2020"], False),
        ("INBOX", "/", ["INBOX"], ["INBOX/*"], True),
        ("INBOX/Sub", "/", ["INBOX"], ["INBOX/*"], False),
        ("INBOX.Work.2025", ".", ["INBOX/Work"], ["INBOX/Work/Old"], True),
        ("INBOX.Work.Old", ".", ["INBOX/Work"], ["INBOX/Work/Old"], False),
    ],
)
def test_should_process_folder(
    folder: str,
    delimiter: str,
    includes: list[str],
    excludes: list[str],
    expected: bool,
) -> None:
    assert mb.should_process_folder(folder, delimiter, includes, excludes) is expected
