#!/usr/bin/env python3
import ssl
from collections.abc import Callable
from typing import Any

import pytest

import mailbox_backup as mb


def test_imap_session_reconnects_and_reselects_folder(
    monkeypatch: pytest.MonkeyPatch,
    make_email: Callable[..., bytes],
    make_fake_imap: Any,
) -> None:
    fake = make_fake_imap({"INBOX": {"1": make_email(), "2": make_email()}}, fail_next_uid=1)
    monkeypatch.setattr(mb.imaplib, "IMAP4_SSL", fake)
    # pyrefly: ignore[implicit-any-lambda]
    monkeypatch.setattr(mb.time, "sleep", lambda _: None)

    with mb.ImapSession("imap.example.com", 993, "user", "secret", max_retries=3) as session:
        status, _ = session.select("INBOX")
        assert status == "OK"

        # First uid() raises ConnectionResetError -> session reconnects, re-selects INBOX, succeeds
        uid_sizes = mb.fetch_uid_sizes(session, chunk_size=1)
        assert set(uid_sizes.keys()) == {"1", "2"}
        assert fake.connect_count == 2
        assert session.current_folder == "INBOX"

        assert fake.ssl_context is not None
        assert fake.ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert fake.ssl_context.check_hostname is True
        assert fake.ssl_context.minimum_version == ssl.TLSVersion.TLSv1_2
