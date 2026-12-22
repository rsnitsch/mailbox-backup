#!/usr/bin/env python3
"""
Create a local copy of your e-mail account via IMAP.

Copyright (C) 2026 Robert Nitsch
"""

import argparse
import base64
import binascii
import email
import fnmatch
import getpass
import imaplib
import json
import logging
import os
import re
import ssl
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import datetime
from email.header import decode_header
from email.message import Message
from email.parser import BytesHeaderParser
from email.utils import parseaddr, parsedate_to_datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from types import TracebackType
from typing import Any, Self, TypeVar

from tqdm import tqdm
from tqdm.contrib.logging import logging_redirect_tqdm

logger = logging.getLogger(__name__)

try:
    __version__ = version("mailbox-backup")
except PackageNotFoundError:  # pragma: no cover
    __version__ = "unknown"

DEFAULT_FILENAME_TEMPLATE = "{date}-{time} {subject:.80} ({sender})"
DEFAULT_DATE_FORMAT = "%Y%m%d"
DEFAULT_TIME_FORMAT = "%H%M%S"

INDEX_FILENAME = ".imap_index.json"
INDEX_SCHEMA_VERSION = 2
UID_FETCH_CHUNK_SIZE = 500
MAX_FILENAME_BYTES = 255
WINDOWS_MAX_PATH = 255
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

RETRIABLE_ERRORS = (imaplib.IMAP4.abort, OSError, TimeoutError, ConnectionError)
T = TypeVar("T")

UNICODE_PUNCTUATION_MAP = str.maketrans(
    {
        "\u2010": "-",  # hyphen
        "\u2011": "-",  # non-breaking hyphen
        "\u2012": "-",  # figure dash
        "\u2013": "-",  # en dash (–)
        "\u2014": "-",  # em dash (—)
        "\u2015": "-",  # horizontal bar (―)
        "\u2212": "-",  # minus sign (−)
        "\u2018": "'",  # left single quotation mark (‘)
        "\u2019": "'",  # right single quotation mark (’)
        "\u201a": "'",  # single low-9 quotation mark (‚)
        "\u2039": "'",  # single left-pointing angle quotation mark (‹)
        "\u203a": "'",  # single right-pointing angle quotation mark (›)
        "\u201c": "'",  # left double quotation mark (“)
        "\u201d": "'",  # right double quotation mark (”)
        "\u201e": "'",  # double low-9 quotation mark („)
        "\u00ab": "'",  # left-pointing double angle quotation mark («)
        "\u00bb": "'",  # right-pointing double angle quotation mark (»)
        "\u2026": "...",  # horizontal ellipsis (…)
    }
)


class ImapSession:
    """Managed IMAP4_SSL connection with automatic reconnect and exponential backoff."""

    def __init__(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        *,
        timeout: float = 60.0,
        max_retries: int = 5,
    ) -> None:
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.timeout = timeout
        self.max_retries = max_retries
        self.conn: imaplib.IMAP4_SSL | None = None
        self.current_folder: str | None = None
        self.current_uidvalidity: str | None = None

        self.ssl_context = ssl.create_default_context()
        self.ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2

    @staticmethod
    def _extract_uidvalidity(conn: imaplib.IMAP4_SSL) -> str | None:
        """Read UIDVALIDITY from the last SELECT response without an extra roundtrip."""
        _, uv_data = conn.response("UIDVALIDITY")
        if uv_data and isinstance(uv_data[0], bytes):
            return uv_data[0].decode("ascii", errors="replace").strip() or None
        return None

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> None:
        self.close()

    def connect(self) -> imaplib.IMAP4_SSL:
        """Open a fresh SSL connection and authenticate."""
        self.close()
        conn = imaplib.IMAP4_SSL(self.host, self.port, timeout=self.timeout, ssl_context=self.ssl_context)

        # Log negotiated TLS protocol, cipher suite, and key exchange group (Python 3.15+)
        sock = conn.socket()
        if isinstance(sock, ssl.SSLSocket):
            cipher = sock.cipher()
            group_fn = getattr(sock, "group", None)
            group = group_fn() if callable(group_fn) else None
            if cipher is not None:
                cipher_name, tls_version, secret_bits = cipher
                group_info = f", group={group}" if group else ""
                logger.info(
                    "TLS connection established: %s, cipher=%s (%d bits)%s",
                    tls_version,
                    cipher_name,
                    secret_bits,
                    group_info,
                )

        conn.login(self.user, self.password)
        self.conn = conn
        logger.info("Connected to %s:%d as %s", self.host, self.port, self.user)

        if self.current_folder is not None:
            status, _ = self.conn.select(f'"{self.current_folder}"', readonly=True)
            if status != "OK":
                raise imaplib.IMAP4.abort(f"Failed to re-select folder: {self.current_folder}")
            self.current_uidvalidity = self._extract_uidvalidity(self.conn)
            logger.debug("Re-selected folder: %s (UIDVALIDITY=%s)", self.current_folder, self.current_uidvalidity)

        return conn

    def close(self) -> None:
        """Close the current connection without raising if the socket is already dead."""
        if self.conn is not None:
            try:
                self.conn.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
            self.conn = None

    def _run_with_retry(self, op_name: str, func: Callable[[imaplib.IMAP4_SSL], T]) -> T:
        """Execute an IMAP operation, reconnecting with exponential backoff on transient failures."""
        for attempt in range(1, self.max_retries + 1):
            conn = self.conn if self.conn is not None else self.connect()
            try:
                return func(conn)
            except RETRIABLE_ERRORS as exc:
                if attempt >= self.max_retries:
                    logger.error("IMAP %s failed after %d attempts: %s", op_name, self.max_retries, exc)
                    raise
                backoff = min(2 ** (attempt - 1) * 2, 30)
                logger.warning(
                    "IMAP %s failed (%s). Reconnecting in %ds (attempt %d/%d)...",
                    op_name,
                    exc,
                    backoff,
                    attempt,
                    self.max_retries,
                )
                self.close()
                time.sleep(backoff)
        raise RuntimeError("Unreachable retry loop exit")

    def list_folders(self) -> tuple[str, list[Any]]:
        return self._run_with_retry("LIST", lambda c: c.list())

    def select(self, raw_folder: str) -> tuple[str, list[Any]]:
        self.current_folder = None
        self.current_uidvalidity = None
        result = self._run_with_retry(f"SELECT {raw_folder}", lambda c: c.select(f'"{raw_folder}"', readonly=True))
        if result[0] == "OK" and self.conn is not None:
            self.current_folder = raw_folder
            self.current_uidvalidity = self._extract_uidvalidity(self.conn)
        return result

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        return self._run_with_retry(f"UID {command}", lambda c: c.uid(command, *args))


def decode_mutf7(text: str) -> str:
    """Decode IMAP modified UTF-7 folder names into standard Unicode strings."""
    result = []
    i = 0
    length = len(text)
    while i < length:
        if text[i] == "&":
            end = text.find("-", i)
            if end == -1:
                result.append(text[i:])
                break
            if end == i + 1:
                result.append("&")
            else:
                b64_part = text[i + 1 : end].replace(",", "/")
                b64_part += "=" * ((4 - len(b64_part) % 4) % 4)
                try:
                    decoded = base64.b64decode(b64_part, validate=True).decode("utf-16-be")
                    result.append(decoded)
                except (binascii.Error, UnicodeDecodeError):
                    result.append(text[i : end + 1])
            i = end + 1
        else:
            result.append(text[i])
            i += 1
    return "".join(result)


def decode_mime_words(value: str | None, fallback: str = "unknown") -> str:
    """Decode MIME encoded-word headers (e.g. =?UTF-8?Q?...?=)."""

    def _decode_bytes_fallback(data: bytes) -> str:
        """Decode unknown 8-bit header bytes, preferring UTF-8 with cp1252 fallback."""
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("cp1252", errors="replace")

    if not value:
        return fallback
    fragments = decode_header(value)
    decoded_parts = []
    for fragment, encoding in fragments:
        if isinstance(fragment, bytes):
            if not encoding or encoding.lower() == "unknown-8bit":
                decoded_parts.append(_decode_bytes_fallback(fragment))
            else:
                try:
                    decoded_parts.append(fragment.decode(encoding, errors="replace"))
                except LookupError:
                    decoded_parts.append(_decode_bytes_fallback(fragment))
        else:
            decoded_parts.append(fragment)
    text = "".join(decoded_parts).strip()
    return text if text else fallback


def extract_address(header_value: str | None) -> str:
    """Extract a clean email address or display name from From/To headers."""
    if not header_value:
        return "unknown"
    decoded = decode_mime_words(header_value, fallback="unknown")
    name, addr = parseaddr(decoded)
    return addr if addr else (name or "unknown")


def extract_message_datetime(msg: Message, uid: str) -> datetime | None:
    """Extract timestamp from Date, Resent-Date, or the newest Received header."""
    for header in ("Date", "Resent-Date"):
        raw = msg.get(header)
        if raw:
            try:
                return parsedate_to_datetime(raw)
            except ValueError:
                logger.debug("Could not parse %s header for UID %s: %s", header, uid, raw)

    # Fallback: parse timestamp after the last semicolon in Received headers (newest first)
    for received in msg.get_all("Received", []):
        if ";" not in received:
            continue
        date_part = received.rsplit(";", 1)[1].strip()
        try:
            return parsedate_to_datetime(date_part)
        except ValueError:
            logger.debug("Could not parse Received date for UID %s: %s", uid, date_part)

    return None


def sanitize_component(name: str, max_len: int | None = None) -> str:
    """Sanitize a string so it is safe as a filename or directory name on Windows/Linux/macOS."""
    cleaned = unicodedata.normalize("NFC", name).translate(UNICODE_PUNCTUATION_MAP)
    cleaned = "".join(
        " " if unicodedata.category(ch) == "Cc" else ch
        for ch in cleaned
        if unicodedata.category(ch) not in {"Cf", "Cs", "Co", "Cn"}
    )
    cleaned = re.sub(r'[\\/*?:"<>|]+', "_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].strip(" .")
    if not cleaned:
        return "unnamed"
    if cleaned.upper() in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    """Truncate a string so its UTF-8 encoding does not exceed max_bytes."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").strip(" .")


def resolve_unique_path(
    folder_path: Path,
    base_name: str,
    ext: str = ".eml",
    current_path: Path | None = None,
) -> Path:
    """Return a non-colliding Path respecting OS filename byte limits and Windows MAX_PATH."""
    reserve_suffix = len(ext.encode("utf-8")) + 6
    max_bytes = MAX_FILENAME_BYTES - reserve_suffix

    if os.name == "nt":
        abs_dir_len = len(str(folder_path.resolve())) + 1
        max_chars = WINDOWS_MAX_PATH - abs_dir_len - len(ext) - 6
        if max_chars < 10:
            raise OSError(f"Directory path too deep for Windows MAX_PATH: {folder_path.resolve()}")
        base_name = base_name[:max_chars].strip(" .")

    safe_base = truncate_utf8_bytes(base_name, max_bytes) or "unnamed"

    candidate = folder_path / f"{safe_base}{ext}"
    counter = 2
    while candidate.exists() and candidate != current_path:
        candidate = folder_path / f"{safe_base}-{counter}{ext}"
        counter += 1
    return candidate


def build_base_filename(msg: Message, uid: str, args: argparse.Namespace) -> str:
    """Build sanitized base filename from email headers using CLI format options."""
    date_str = "00000000"
    time_str = "000000"
    dt = extract_message_datetime(msg, uid)
    if dt is not None:
        date_str = dt.strftime(args.date_format)
        time_str = dt.strftime(args.time_format)

    fields = {
        "date": sanitize_component(date_str),
        "time": sanitize_component(time_str),
        "sender": sanitize_component(extract_address(msg["From"])),
        "recipient": sanitize_component(extract_address(msg["To"])),
        "subject": sanitize_component(decode_mime_words(msg["Subject"], "no_subject")),
        "uid": uid,
    }

    try:
        formatted = args.format.format(**fields)
    except KeyError as exc:
        logger.error("Invalid placeholder in --format: %s", exc)
        sys.exit(1)

    sanitized_base_filename = sanitize_component(formatted)
    if dt is None:
        logger.warning("Could not determine date and time for UID %s (%s)", uid, sanitized_base_filename)
    return sanitized_base_filename


def parse_folder_list(raw_folders: Sequence[bytes | tuple[bytes, bytes] | None]) -> list[tuple[str, str]]:
    """Parse IMAP LIST output into a list of (delimiter, raw_folder_name) tuples."""
    folders: list[tuple[str, str]] = []
    pattern = re.compile(r'^\([^)]*\)\s+(?:"([^"]+)"|NIL)\s+(?:"(.*)"|(.*))$')
    for item in raw_folders:
        if not item:
            continue
        if isinstance(item, tuple):
            # imaplib returns a (prefix, literal) pair followed by a separate trailer.
            # Keep the quoted-string escaping used when SELECT wraps the raw name.
            prefix, literal = item
            marker = b"{%d}" % len(literal)
            if not prefix.endswith(marker):
                continue
            escaped = literal.replace(b"\\", b"\\\\").replace(b'"', b'\\"')
            item = prefix.removesuffix(marker) + b'"' + escaped + b'"'
        decoded = item.decode("ascii", errors="replace").strip()
        match = pattern.match(decoded)
        if not match:
            logger.debug("Could not parse folder line: %s", decoded)
            continue
        delimiter = match.group(1) or "/"
        folder_name = match.group(2) if match.group(2) is not None else match.group(3)
        if folder_name:
            folders.append((delimiter, folder_name))
    return folders


def _matches_folder_patterns(
    folder_display_name: str,
    delimiter: str,
    patterns: list[str],
) -> bool:
    """Check if a folder or any of its parent folders matches any glob pattern."""
    if not patterns:
        return False

    parts = folder_display_name.split(delimiter)
    slash_prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    raw_prefixes = [delimiter.join(parts[:i]) for i in range(1, len(parts) + 1)] if delimiter != "/" else []

    for pat in patterns:
        clean_slash_pat = pat.rstrip("/")
        if any(fnmatch.fnmatchcase(p, clean_slash_pat) for p in slash_prefixes):
            return True

        if raw_prefixes:
            clean_raw_pat = pat.rstrip(delimiter)
            if any(fnmatch.fnmatchcase(p, clean_raw_pat) for p in raw_prefixes):
                return True

    return False


def is_excluded(
    folder_display_name: str,
    delimiter: str,
    patterns: list[str],
) -> bool:
    """Check if a folder or any of its parent folders matches an exclusion glob pattern."""
    return _matches_folder_patterns(folder_display_name, delimiter, patterns)


def should_process_folder(
    folder_display_name: str,
    delimiter: str,
    includes: list[str],
    excludes: list[str],
) -> bool:
    """Return True if a folder passes both include and exclude glob filters."""
    if includes and not _matches_folder_patterns(folder_display_name, delimiter, includes):
        return False
    return not _matches_folder_patterns(folder_display_name, delimiter, excludes)


def fetch_uid_sizes(session: ImapSession, chunk_size: int = UID_FETCH_CHUNK_SIZE) -> dict[str, int]:
    """Fetch mapping of UID -> RFC822.SIZE in chunks to avoid server response timeouts."""
    status, search_data = session.uid("search", None, "ALL")
    if status != "OK" or not search_data or not search_data[0]:
        return {}

    all_uids = search_data[0].decode("ascii").split()
    uid_sizes: dict[str, int] = {}
    uid_pattern = re.compile(rb"UID\s+(\d+)")
    size_pattern = re.compile(rb"RFC822\.SIZE\s+(\d+)")

    for i in range(0, len(all_uids), chunk_size):
        chunk = all_uids[i : i + chunk_size]
        uid_set = ",".join(chunk)
        fetch_status, data = session.uid("fetch", uid_set, "(UID RFC822.SIZE)")
        if fetch_status != "OK" or not data or data == [None]:
            continue

        for item in data:
            raw_line = item[0] if isinstance(item, tuple) else item
            if not isinstance(raw_line, bytes):
                continue
            uid_match = uid_pattern.search(raw_line)
            size_match = size_pattern.search(raw_line)
            if uid_match and size_match:
                uid_sizes[uid_match.group(1).decode("ascii")] = int(size_match.group(1))

    return uid_sizes


def load_password(args: argparse.Namespace) -> str:
    """Resolve IMAP password from CLI arg, file, or interactive prompt."""
    if args.password_file:
        pw_path: Path = args.password_file
        if not pw_path.is_file():
            logger.error("Password file not found: %s", pw_path)
            sys.exit(1)
        return pw_path.read_text(encoding="utf-8").strip()
    if args.password:
        return args.password
    return getpass.getpass(f"IMAP password for {args.user}: ")


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes to path atomically via a temporary file in the same directory."""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=".tmp-",
            suffix=".part",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(data)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with suppress(OSError):
                tmp_path.unlink()


def load_folder_index(index_path: Path) -> tuple[str | None, dict[str, str]]:
    """Load folder UID index, supporting both current (v2) and legacy flat (v1) formats."""
    if not index_path.is_file():
        return None, {}

    try:
        raw_data: Any = json.loads(index_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.warning("Corrupted index in %s, rebuilding.", index_path.parent)
        return None, {}

    if not isinstance(raw_data, dict):
        logger.warning("Invalid index format in %s, rebuilding.", index_path.parent)
        return None, {}

    # Current v2 format: {"schema_version": 2, "mailbox_backup_version": ..., "uidvalidity": ..., "uids": {...}}
    if "uids" in raw_data and isinstance(raw_data["uids"], dict):
        raw_uv = raw_data.get("uidvalidity")
        uidvalidity = str(raw_uv) if raw_uv is not None else None
        uids = {str(k): str(v) for k, v in raw_data["uids"].items()}
        return uidvalidity, uids

    # Legacy v1 format: flat {"<uid>": "<filename>"} mapping
    if all(isinstance(k, str) and isinstance(v, str) for k, v in raw_data.items()):
        logger.debug("Migrating legacy v1 index in %s", index_path.parent)
        return None, dict(raw_data)

    logger.warning("Unrecognized index structure in %s, rebuilding.", index_path.parent)
    return None, {}


def save_folder_index(index_path: Path, uidvalidity: str | None, uid_index: dict[str, str]) -> None:
    """Persist folder UID index in v2 format."""
    payload = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "mailbox_backup_version": __version__,
        "uidvalidity": uidvalidity,
        "uids": uid_index,
    }
    atomic_write_bytes(index_path, json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8"))


def cmd_list(session: ImapSession, excludes: list[str], includes: list[str] | None = None) -> None:
    """List all remote folders alphabetically with their message counts."""
    status, raw_folders = session.list_folders()
    if status != "OK" or not raw_folders:
        logger.error("Failed to retrieve folder list.")
        return

    folders = parse_folder_list(raw_folders)
    decoded_folders = sorted(
        ((decode_mutf7(raw_name), raw_name, delimiter) for delimiter, raw_name in folders),
        key=lambda item: item[0].casefold(),
    )

    logger.info("%-50s | %10s", "Remote Folder", "Messages")
    logger.info("-" * 63)

    total = 0
    include_patterns = includes or []
    for display_name, raw_name, delimiter in decoded_folders:
        if not should_process_folder(display_name, delimiter, include_patterns, excludes):
            logger.debug("Filtered out folder: %s", display_name)
            continue

        sel_status, count_data = session.select(raw_name)
        if sel_status != "OK":
            logger.info("%-50s | %10s", display_name, "N/A")
            continue

        count = int(count_data[0])
        total += count
        logger.info("%-50s | %10d", display_name, count)

    logger.info("-" * 63)
    logger.info("%-50s | %10d", "TOTAL", total)


def cmd_backup(session: ImapSession, args: argparse.Namespace) -> None:
    """Download all non-excluded folders into local .eml files with size verification."""
    status, raw_folders = session.list_folders()
    if status != "OK" or not raw_folders:
        logger.error("Failed to retrieve folder list.")
        return

    folders = parse_folder_list(raw_folders)
    decoded_folders = sorted(
        ((decode_mutf7(raw_name), raw_name, delimiter) for delimiter, raw_name in folders),
        key=lambda item: item[0].casefold(),
    )

    header_parser = BytesHeaderParser()
    summary: list[tuple[str, int, int, int, int, int]] = []

    # Pre-scan selectable folders to determine total remote message count
    folder_plan: list[tuple[str, str, str, int]] = []
    for display_name, raw_name, delimiter in decoded_folders:
        if not should_process_folder(display_name, delimiter, args.include, args.exclude):
            logger.info("Skipping filtered folder: %s", display_name)
            continue

        sel_status, count_data = session.select(raw_name)
        if sel_status != "OK":
            logger.warning("Skipping unselectable folder: %s", display_name)
            continue

        folder_plan.append((delimiter, raw_name, display_name, int(count_data[0])))

    total_messages = sum(count for _, _, _, count in folder_plan)

    with logging_redirect_tqdm(), tqdm(total=total_messages, desc="Total", unit="mail", position=0) as total_pbar:
        for delimiter, raw_name, display_name, server_count in folder_plan:
            sel_status, _ = session.select(raw_name)
            if sel_status != "OK":
                logger.warning("Skipping unselectable folder: %s", display_name)
                continue

            parts = [sanitize_component(p, max_len=60) for p in display_name.split(delimiter)]
            folder_path = args.out.joinpath(*parts)

            if server_count == 0:
                local_eml_count = (
                    sum(1 for f in folder_path.iterdir() if f.is_file() and f.suffix == ".eml")
                    if folder_path.is_dir()
                    else 0
                )
                summary.append((display_name, 0, local_eml_count, 0, 0, 0))
                logger.debug("Skipping empty folder: %s", display_name)
                continue

            folder_path.mkdir(parents=True, exist_ok=True)

            index_path = folder_path / INDEX_FILENAME
            remote_uidvalidity = session.current_uidvalidity
            stored_uidvalidity, uid_index = load_folder_index(index_path)

            if (
                stored_uidvalidity is not None
                and remote_uidvalidity is not None
                and stored_uidvalidity != remote_uidvalidity
            ):
                logger.warning(
                    "UIDVALIDITY changed for folder '%s' (%s -> %s). "
                    "Resetting UID index to avoid overwriting existing files.",
                    display_name,
                    stored_uidvalidity,
                    remote_uidvalidity,
                )
                uid_index: dict[str, str] = {}

            uid_sizes = fetch_uid_sizes(session)
            skipped = 0
            renamed = 0
            downloaded = 0

            try:
                with tqdm(
                    total=len(uid_sizes),
                    desc=display_name[:30],
                    unit="mail",
                    position=1,
                    leave=False,
                ) as folder_pbar:
                    for uid, remote_size in uid_sizes.items():
                        try:
                            existing_name = uid_index.get(uid)
                            if existing_name:
                                existing_file = folder_path / existing_name
                                if existing_file.is_file() and existing_file.stat().st_size == remote_size:
                                    if args.update_existing_filenames:
                                        with existing_file.open("rb") as fh:
                                            msg_headers = header_parser.parse(fh)
                                        base_name = build_base_filename(msg_headers, uid, args)
                                        new_path = resolve_unique_path(
                                            folder_path,
                                            base_name,
                                            ext=".eml",
                                            current_path=existing_file,
                                        )
                                        if new_path != existing_file:
                                            existing_file.rename(new_path)
                                            uid_index[uid] = new_path.name
                                            renamed += 1
                                            logger.debug(
                                                "Renamed UID %s: %s -> %s",
                                                uid,
                                                existing_file.name,
                                                new_path.name,
                                            )
                                        else:
                                            skipped += 1
                                    else:
                                        skipped += 1
                                        logger.debug(
                                            "Skipping UID %s (%s, %d bytes)",
                                            uid,
                                            existing_name,
                                            remote_size,
                                        )
                                    continue

                                logger.debug(
                                    "Size mismatch or missing file for UID %s (expected %d bytes). Re-downloading.",
                                    uid,
                                    remote_size,
                                )

                            res, msg_data = session.uid("fetch", uid, "(RFC822)")
                            if res != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                                logger.warning("Failed to fetch UID %s in '%s'", uid, display_name)
                                continue

                            raw_email = msg_data[0][1]
                            msg = email.message_from_bytes(raw_email)
                            base_name = build_base_filename(msg, uid, args)

                            existing_path = (folder_path / existing_name) if existing_name else None
                            if existing_path and existing_path.is_file() and not args.update_existing_filenames:
                                target_file = existing_path
                            else:
                                target_file = resolve_unique_path(
                                    folder_path, base_name, ext=".eml", current_path=existing_path
                                )

                            atomic_write_bytes(target_file, raw_email)
                            if existing_path and existing_path.is_file() and target_file != existing_path:
                                existing_path.unlink()

                            uid_index[uid] = target_file.name
                            downloaded += 1
                            logger.debug("Saved UID %s -> %s (%d bytes)", uid, target_file.name, len(raw_email))

                            if args.delay > 0:
                                time.sleep(args.delay)
                        finally:
                            folder_pbar.update(1)
                            total_pbar.update(1)
            finally:
                # Always persist index progress even on Ctrl+C or unrecoverable network error
                save_folder_index(index_path, remote_uidvalidity, uid_index)

            local_eml_count = sum(1 for f in folder_path.iterdir() if f.is_file() and f.suffix == ".eml")
            summary.append((display_name, server_count, local_eml_count, skipped, renamed, downloaded))
            logger.info(
                "Folder '%s': server=%d, local=%d (skipped=%d, renamed=%d, new=%d)",
                display_name,
                server_count,
                local_eml_count,
                skipped,
                renamed,
                downloaded,
            )

    logger.info("")
    logger.info(
        "%-36s | %7s | %7s | %7s | %7s | %7s | %s",
        "Folder",
        "Server",
        "Local",
        "Skipped",
        "Renamed",
        "New",
        "Status",
    )
    logger.info("-" * 98)
    for name, srv, loc, skp, ren, dwn in summary:
        status_str = "OK" if srv == loc else ("LOCAL_EXTRA" if loc > srv else "MISMATCH")
        logger.info(
            "%-36s | %7d | %7d | %7d | %7d | %7d | %s",
            name[:36],
            srv,
            loc,
            skp,
            ren,
            dwn,
            status_str,
        )


def cmd_diff(session: ImapSession, args: argparse.Namespace) -> None:
    """Show differences between remote IMAP folders and the local backup without modifying files."""
    status, raw_folders = session.list_folders()
    if status != "OK" or not raw_folders:
        logger.error("Failed to retrieve folder list.")
        return

    folders = parse_folder_list(raw_folders)
    decoded_folders = sorted(
        ((decode_mutf7(raw_name), raw_name, delimiter) for delimiter, raw_name in folders),
        key=lambda item: item[0].casefold(),
    )

    total_remote_only = 0
    total_size_mismatch = 0
    total_local_extra = 0
    total_untracked = 0

    for display_name, raw_name, delimiter in decoded_folders:
        if not should_process_folder(display_name, delimiter, args.include, args.exclude):
            logger.debug("Filtered out folder: %s", display_name)
            continue

        sel_status, count_data = session.select(raw_name)
        if sel_status != "OK":
            logger.warning("Skipping unselectable folder: %s", display_name)
            continue

        server_count = int(count_data[0])
        parts = [sanitize_component(p, max_len=60) for p in display_name.split(delimiter)]
        folder_path = args.out.joinpath(*parts)

        uid_sizes = fetch_uid_sizes(session) if server_count > 0 else {}
        remote_uidvalidity = session.current_uidvalidity
        stored_uidvalidity, uid_index = load_folder_index(folder_path / INDEX_FILENAME)

        uidvalidity_changed = (
            stored_uidvalidity is not None
            and remote_uidvalidity is not None
            and stored_uidvalidity != remote_uidvalidity
        )
        if uidvalidity_changed:
            logger.warning(
                "UIDVALIDITY changed for folder '%s' (%s -> %s).",
                display_name,
                stored_uidvalidity,
                remote_uidvalidity,
            )

        local_eml_files: set[str] = (
            {f.name for f in folder_path.iterdir() if f.is_file() and f.suffix == ".eml"}
            if folder_path.is_dir()
            else set()
        )

        remote_only: list[tuple[str, int]] = []
        size_mismatch: list[tuple[str, str, int, int]] = []
        local_extra: list[tuple[str, str]] = []
        referenced_files: set[str] = set()

        effective_index: dict[str, str] = {} if uidvalidity_changed else uid_index

        for uid, remote_size in uid_sizes.items():
            existing_name = effective_index.get(uid)
            if existing_name and existing_name in local_eml_files:
                referenced_files.add(existing_name)
                local_size = (folder_path / existing_name).stat().st_size
                if local_size != remote_size:
                    size_mismatch.append((uid, existing_name, local_size, remote_size))
            else:
                remote_only.append((uid, remote_size))

        for uid, filename in effective_index.items():
            if uid not in uid_sizes and filename in local_eml_files:
                referenced_files.add(filename)
                local_extra.append((uid, filename))

        untracked = sorted(local_eml_files - referenced_files)

        if not (remote_only or size_mismatch or local_extra or untracked):
            logger.debug("Folder '%s': OK", display_name)
            continue

        total_remote_only += len(remote_only)
        total_size_mismatch += len(size_mismatch)
        total_local_extra += len(local_extra)
        total_untracked += len(untracked)

        logger.info("Folder: %s", display_name)
        for uid, filename in local_extra:
            logger.info("  [LOCAL_EXTRA]   UID %-8s %s", uid, filename)
        for filename in untracked:
            logger.info("  [UNTRACKED]     %s", filename)
        for uid, remote_size in remote_only:
            logger.info("  [REMOTE_ONLY]   UID %-8s (%d bytes)", uid, remote_size)
        for uid, filename, local_size, remote_size in size_mismatch:
            logger.info(
                "  [SIZE_MISMATCH] UID %-8s %s (local=%d, server=%d)",
                uid,
                filename,
                local_size,
                remote_size,
            )

    if total_remote_only == 0 and total_size_mismatch == 0 and total_local_extra == 0 and total_untracked == 0:
        logger.info("No differences found.")
    else:
        logger.info("")
        logger.info(
            "Diff summary: local_extra=%d, untracked=%d, remote_only=%d, size_mismatch=%d",
            total_local_extra,
            total_untracked,
            total_remote_only,
            total_size_mismatch,
        )


def _add_common_arguments(target: argparse.ArgumentParser, *, is_subparser: bool = False) -> None:
    """Register common CLI options on either the root parser or a subparser."""

    # Use SUPPRESS on subparsers so they do not overwrite values parsed by the root parser
    def default(val: object) -> object:
        return argparse.SUPPRESS if is_subparser else val

    group = target.add_argument_group("common options")
    group.add_argument("--host", default=default(None), help="IMAP server hostname (required)")
    group.add_argument(
        "--port",
        type=int,
        default=default(993),
        help="IMAP SSL port (default: 993)",
    )
    group.add_argument("--user", default=default(None), help="IMAP username / email (required)")
    pw_group = group.add_mutually_exclusive_group()
    pw_group.add_argument("--password", default=default(None), help="IMAP password")
    pw_group.add_argument(
        "--password-file",
        type=Path,
        default=default(None),
        help="Path to file containing IMAP password",
    )
    group.add_argument(
        "-i",
        "--include",
        action="append",
        default=default([]),
        help=(
            "Folder glob pattern to include, including its subfolders "
            "(if specified, only matching folders are processed; can be combined with --exclude "
            "and specified multiple times)"
        ),
    )
    group.add_argument(
        "-e",
        "--exclude",
        action="append",
        default=default([]),
        help=(
            "Folder glob pattern to exclude, including its subfolders "
            "(e.g. 'Trash' excludes Trash and all subfolders; 'Trash/*' excludes only subfolders; "
            "can be specified multiple times)"
        ),
    )
    group.add_argument(
        "--timeout",
        type=float,
        default=default(60.0),
        help="Socket timeout in seconds (default: 60.0)",
    )
    group.add_argument(
        "--retries",
        type=int,
        default=default(5),
        help="Max reconnect retries on transient IMAP/network errors (default: 5)",
    )
    group.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=default(False),
        help="Enable debug logging",
    )
    group.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mailbox-backup",
        description="IMAP mailbox to .eml backup CLI.",
    )
    _add_common_arguments(parser, is_subparser=False)

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_list = subparsers.add_parser("list", help="List remote folders and message counts")
    _add_common_arguments(p_list, is_subparser=True)

    p_backup = subparsers.add_parser("backup", help="Backup mailbox to .eml files")
    _add_common_arguments(p_backup, is_subparser=True)
    p_backup.add_argument("--out", type=Path, required=True, help="Output directory")
    p_backup.add_argument(
        "--format",
        default=DEFAULT_FILENAME_TEMPLATE,
        help=(
            "Filename template without extension. "
            "Placeholders: {date}, {time}, {sender}, {recipient}, {subject}, {uid} "
            "(default: %(default)s)"
        ),
    )
    p_backup.add_argument(
        "--date-format",
        default=DEFAULT_DATE_FORMAT,
        help="strftime format for {date} (default: %(default)s)",
    )
    p_backup.add_argument(
        "--time-format",
        default=DEFAULT_TIME_FORMAT,
        help="strftime format for {time} (default: %(default)s)",
    )
    p_backup.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Optional delay in seconds between email downloads to avoid rate limits (default: 0.0)",
    )
    p_backup.add_argument(
        "--update-existing-filenames",
        action="store_true",
        help="Rename already downloaded .eml files locally if they do not match the current --format",
    )

    p_diff = subparsers.add_parser("diff", help="Show differences between remote mailbox and local backup")
    _add_common_arguments(p_diff, is_subparser=True)
    p_diff.add_argument("--out", type=Path, required=True, help="Local backup directory to compare against")

    return parser


def _run() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if not args.host or not args.user:
        parser.error("the following arguments are required: --host, --user")

    log_format = "%(levelname)s: %(message)s" if args.verbose else "%(message)s"
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format=log_format)
    logger.info("mailbox-backup %s", __version__)

    password = load_password(args)

    with ImapSession(
        args.host,
        args.port,
        args.user,
        password,
        timeout=args.timeout,
        max_retries=args.retries,
    ) as session:
        if args.command == "list":
            cmd_list(session, args.exclude, args.include)
        elif args.command == "backup":
            cmd_backup(session, args)
        elif args.command == "diff":
            cmd_diff(session, args)


def main() -> None:
    try:
        _run()
    except KeyboardInterrupt:  # pragma: no cover
        print("\nInterrupted by user.", file=sys.stderr)


if __name__ == "__main__":  # pragma: no cover
    main()
