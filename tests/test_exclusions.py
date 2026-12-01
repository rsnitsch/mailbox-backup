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
