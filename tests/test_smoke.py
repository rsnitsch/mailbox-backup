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
    assert index_data["schema_version"] == mb.INDEX_SCHEMA_VERSION
    assert index_data["mailbox_backup_version"] == mb.__version__
    assert index_data["uidvalidity"] == "100"
    assert set(index_data["uids"].keys()) == {"10", "11"}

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


def test_main_smoke_migrates_legacy_v1_index(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    make_email: Callable[..., bytes],
    make_fake_imap: Any,
) -> None:
    msg1 = make_email(subject="Existing Mail", date="Mon, 21 Apr 2025 11:01:15 +0200")
    fake = make_fake_imap({"INBOX": {"10": msg1}}, uidvalidity={"INBOX": "555"})
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake)

    out_dir = tmp_path / "backup"
    inbox_dir = out_dir / "INBOX"
    inbox_dir.mkdir(parents=True)

    # Pre-populate a legacy v1 flat index and matching .eml file
    existing_file = inbox_dir / "legacy.eml"
    existing_file.write_bytes(msg1)
    (inbox_dir / mb.INDEX_FILENAME).write_text(json.dumps({"10": "legacy.eml"}), encoding="utf-8")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "mailbox-backup",
            "backup",
            "--host",
            "imap.example.com",
            "--user",
            "user@example.com",
            "--password",
            "secret",
            "--out",
            str(out_dir),
        ],
    )
    mb.main()

    # Must skip re-downloading and upgrade the index to v2 with UIDVALIDITY
    assert fake.rfc822_fetch_count == 0
    index_data = json.loads((inbox_dir / mb.INDEX_FILENAME).read_text(encoding="utf-8"))
    assert index_data["schema_version"] == mb.INDEX_SCHEMA_VERSION
    assert index_data["uidvalidity"] == "555"
    assert index_data["uids"] == {"10": "legacy.eml"}


def test_main_smoke_uidvalidity_change_resets_index_without_overwriting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    make_email: Callable[..., bytes],
    make_fake_imap: Any,
) -> None:
    old_msg = make_email(subject="Same Subject", date="Mon, 21 Apr 2025 11:01:15 +0200", body="Old body")
    new_msg = make_email(subject="Same Subject", date="Mon, 21 Apr 2025 11:01:15 +0200", body="New body after rebuild")

    out_dir = tmp_path / "backup"
    argv = [
        "mailbox-backup",
        "backup",
        "--host",
        "imap.example.com",
        "--user",
        "user@example.com",
        "--password",
        "secret",
        "--out",
        str(out_dir),
    ]

    # 1. Initial backup with UIDVALIDITY 100
    fake1 = make_fake_imap({"INBOX": {"10": old_msg}}, uidvalidity={"INBOX": "100"})
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake1)
    monkeypatch.setattr(sys, "argv", argv)
    mb.main()

    # 2. Server rebuilds folder: UID 10 is reused with a different message and UIDVALIDITY 200
    fake2 = make_fake_imap({"INBOX": {"10": new_msg}}, uidvalidity={"INBOX": "200"})
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake2)
    with caplog.at_level(logging.WARNING):
        mb.main()

    assert "UIDVALIDITY changed" in caplog.text
    inbox_dir = out_dir / "INBOX"
    eml_files = sorted(inbox_dir.glob("*.eml"))

    # Both the old and the new .eml must be preserved (no overwrite)
    assert len(eml_files) == 2
    contents = {p.read_bytes() for p in eml_files}
    assert contents == {old_msg, new_msg}

    index_data = json.loads((inbox_dir / mb.INDEX_FILENAME).read_text(encoding="utf-8"))
    assert index_data["uidvalidity"] == "200"
    assert set(index_data["uids"].keys()) == {"10"}


def test_main_smoke_diff_reports_local_extra_untracked_and_remote_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    make_email: Callable[..., bytes],
    make_fake_imap: Any,
) -> None:
    msg_synced = make_email(subject="Synced Mail", date="Mon, 21 Apr 2025 11:01:15 +0200")
    msg_deleted = make_email(subject="Deleted On Server", date="Tue, 22 Apr 2025 09:00:00 +0000")
    msg_new_remote = make_email(subject="New On Server", date="Wed, 23 Apr 2025 10:00:00 +0000")

    out_dir = tmp_path / "backup"
    common_args = [
        "--host",
        "imap.example.com",
        "--user",
        "user@example.com",
        "--password",
        "secret",
        "--out",
        str(out_dir),
        "-i",
        "INBOX",
    ]

    # 1. Initial backup with UID 10 and 11
    fake1 = make_fake_imap({"INBOX": {"10": msg_synced, "11": msg_deleted}, "Sent": {"1": msg_synced}})
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake1)
    monkeypatch.setattr(sys, "argv", ["mailbox-backup", "backup", *common_args])
    mb.main()

    assert not (out_dir / "Sent").exists()

    # Add an untracked local .eml file
    (out_dir / "INBOX" / "manual_extra.eml").write_bytes(b"Subject: Manual\r\n\r\nHi")

    # 2. Remote state changes: UID 11 deleted, UID 12 added
    fake2 = make_fake_imap({"INBOX": {"10": msg_synced, "12": msg_new_remote}, "Sent": {"1": msg_synced}})
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake2)
    monkeypatch.setattr(sys, "argv", ["mailbox-backup", "diff", *common_args])

    with caplog.at_level(logging.INFO):
        mb.main()

    assert "[LOCAL_EXTRA]" in caplog.text
    assert "Deleted On Server" in caplog.text
    assert "[UNTRACKED]" in caplog.text
    assert "manual_extra.eml" in caplog.text
    assert "[REMOTE_ONLY]" in caplog.text
    assert "UID 12" in caplog.text
    assert "local_extra=1, untracked=1, remote_only=1, size_mismatch=0" in caplog.text
