#!/usr/bin/env python3
from collections.abc import Callable
from typing import Any

import pytest


def _make_email_bytes(
    subject: str = "Test Subject",
    sender: str = "Alice <alice@example.com>",
    recipient: str = "bob@example.com",
    date: str | None = "Mon, 21 Apr 2025 11:01:15 +0200",
    extra_headers: list[tuple[str, str]] | None = None,
    body: str = "Hello World!",
) -> bytes:
    """Build a minimal RFC 822 email as bytes for testing."""
    lines: list[str] = [
        f"From: {sender}",
        f"To: {recipient}",
        f"Subject: {subject}",
    ]
    if date is not None:
        lines.append(f"Date: {date}")
    if extra_headers:
        for key, value in extra_headers:
            lines.append(f"{key}: {value}")
    lines.extend(["", body])
    return "\r\n".join(lines).encode("utf-8")


class FakeIMAP4SSL:
    """In-memory mock of imaplib.IMAP4_SSL for smoke and retry tests."""

    def __init__(
        self,
        folders: dict[str, dict[str, bytes]],
        *,
        delimiter: str = "/",
        fail_next_uid: int = 0,
        uidvalidity: dict[str, str] | None = None,
    ) -> None:
        self.folders = folders
        self.delimiter = delimiter
        self.fail_next_uid = fail_next_uid
        self.uidvalidity = uidvalidity or {}
        self.selected: str | None = None
        self.logged_in = False
        self.logged_out = False
        self.rfc822_fetch_count = 0
        self.connect_count = 0

    def __call__(
        self,
        host: str,
        port: int,
        *,
        ssl_context: Any = None,
        timeout: float | None = None,
    ) -> "FakeIMAP4SSL":
        self.connect_count += 1
        self.logged_out = False
        self.ssl_context = ssl_context
        return self

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        self.logged_in = True
        return ("OK", [b"Logged in"])

    def logout(self) -> tuple[str, list[bytes]]:
        self.logged_out = True
        return ("BYE", [b"Logged out"])

    def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        clean_name = mailbox.strip('"')
        if clean_name not in self.folders:
            return ("NO", [b"Mailbox does not exist"])
        self.selected = clean_name
        count = len(self.folders[clean_name])
        return ("OK", [str(count).encode("ascii")])

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        if self.fail_next_uid > 0:
            self.fail_next_uid -= 1
            raise ConnectionResetError("Simulated transient reset")

        assert self.selected is not None
        messages = self.folders[self.selected]
        cmd = command.lower()

        if cmd == "search":
            uids = " ".join(messages.keys()).encode("ascii")
            return ("OK", [uids])

        if cmd == "fetch":
            uid_spec, query = args[0], args[1]
            if "RFC822.SIZE" in query:
                data: list[bytes] = []
                for idx, uid in enumerate(uid_spec.split(","), start=1):
                    if uid in messages:
                        size = len(messages[uid])
                        data.append(f"{idx} (UID {uid} RFC822.SIZE {size})".encode("ascii"))
                return ("OK", data)

            if "(RFC822)" in query:
                self.rfc822_fetch_count += 1
                raw = messages[uid_spec]
                header = f"1 (UID {uid_spec} RFC822 {{{len(raw)}}})".encode("ascii")
                return ("OK", [(header, raw), b")"])

        return ("BAD", [b"Unsupported command"])

    def response(self, code: str) -> tuple[str, list[bytes | None]]:
        if code == "UIDVALIDITY" and self.selected is not None:
            uv = self.uidvalidity.get(self.selected, "100")
            return (code, [uv.encode("ascii")])
        return (code, [None])

    def socket(self) -> None:
        """Return None to mimic a mock connection without a real SSLSocket."""

    def list(self) -> tuple[str, list[bytes]]:
        raw = [f'(\\HasNoChildren) "{self.delimiter}" "{name}"'.encode("ascii") for name in self.folders]
        return ("OK", raw)


@pytest.fixture
def make_email() -> Callable[..., bytes]:
    return _make_email_bytes


@pytest.fixture
def make_fake_imap() -> type[FakeIMAP4SSL]:
    return FakeIMAP4SSL
