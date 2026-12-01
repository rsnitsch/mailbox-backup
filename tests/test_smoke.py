#!/usr/bin/env python3
import json
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import mailbox_backup as mb


def test_main_smoke_version(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["mailbox-backup", "--version"])
    with pytest.raises(SystemExit) as exc_info:
        mb.main()
    assert exc_info.value.code == 0
    assert "mailbox-backup" in capsys.readouterr().out


def test_main_smoke_list(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    make_email: Callable[..., bytes],
    make_fake_imap: Any,
) -> None:
    fake = make_fake_imap(
        {
            "INBOX": {"1": make_email()},
            "Trash": {"1": make_email()},
        }
    )
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "mailbox-backup",
            "list",
            "--host",
            "imap.example.com",
            "--user",
            "user@example.com",
            "--password",
            "secret",
            "-e",
            "Trash",
        ],
    )

    with caplog.at_level(logging.INFO):
        mb.main()

    assert fake.logged_in
    assert fake.logged_out
    assert "INBOX" in caplog.text
    assert "TOTAL" in caplog.text


def test_main_smoke_backup_incremental_and_rename(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    make_email: Callable[..., bytes],
    make_fake_imap: Any,
) -> None:
    msg1 = make_email(subject="\ufeffHello World", date="Mon, 21 Apr 2025 11:01:15 +0200")
    msg2 = make_email(
        subject="No Date Header",
        date=None,
        extra_headers=[("Received", "from a by b; Tue, 22 Apr 2025 09:00:00 +0000")],
    )
    fake = make_fake_imap(
        {
            "INBOX": {"10": msg1, "11": msg2},
            "EmptyFolder": {},
            "Trash": {"1": make_email(subject="Deleted")},
            "Trash/Sub": {"2": make_email(subject="Deleted Sub")},
        }
    )
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake)

    pw_file = tmp_path / "pw.txt"
    pw_file.write_text("secret\n", encoding="utf-8")
    out_dir = tmp_path / "backup"

    base_argv = [
        "mailbox-backup",
        "backup",
        "--host",
        "imap.example.com",
        "--user",
        "user@example.com",
        "--password-file",
        str(pw_file),
        "--out",
        str(out_dir),
        "-e",
        "Trash",
    ]

    # 1. Initial backup
    monkeypatch.setattr(sys, "argv", base_argv)
    mb.main()

    inbox_dir = out_dir / "INBOX"
    assert inbox_dir.is_dir()
    assert not (out_dir / "EmptyFolder").exists()
    assert not (out_dir / "Trash").exists()

    eml_files = sorted(p.name for p in inbox_dir.glob("*.eml"))
    assert len(eml_files) == 2
    assert all("\ufeff" not in name for name in eml_files)
    assert any(name.startswith("20250421-110115 Hello World") for name in eml_files)
    assert any(name.startswith("20250422-090000 No Date Header") for name in eml_files)
    assert fake.rfc822_fetch_count == 2

    index_data = json.loads((inbox_dir / mb.INDEX_FILENAME).read_text(encoding="utf-8"))
    assert set(index_data.keys()) == {"10", "11"}

    # 2. Second run must skip both messages without fetching RFC822 again
    monkeypatch.setattr(sys, "argv", base_argv)
    mb.main()
    assert fake.rfc822_fetch_count == 2

    # 3. Third run with --update-existing-filenames renames locally without re-downloading
    monkeypatch.setattr(
        sys,
        "argv",
        [*base_argv, "--format", "{date}_{uid}", "--update-existing-filenames"],
    )
    mb.main()
    assert fake.rfc822_fetch_count == 2
    assert sorted(p.name for p in inbox_dir.glob("*.eml")) == [
        "20250421_10.eml",
        "20250422_11.eml",
    ]
