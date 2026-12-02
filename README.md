# mailbox-backup

[![PyPI - Version](https://img.shields.io/pypi/v/mailbox-backup.svg)](https://pypi.org/project/mailbox-backup/)
[![Python](https://img.shields.io/badge/Python-3.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue.svg)](https://www.python.org/)
[![Tests](https://github.com/rsnitsch/mailbox-backup/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/rsnitsch/mailbox-backup/actions/workflows/test.yml)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

A fast, reliable CLI tool to back up entire IMAP mailboxes to individual `.eml` (RFC 822) files while preserving the
remote folder hierarchy.

## Features

- **Individual `.eml` files:** Saves every email as a standard `.eml` file in a mirrored local directory structure.
- **Incremental, Size-Verified & `UIDVALIDITY`-Aware:** Tracks downloaded messages and folder `UIDVALIDITY` via
  `.imap_index.json`. Existing emails are only skipped if both the file exists and its exact byte size matches the
  server's `RFC822.SIZE`. If a server migration or index rebuild changes `UIDVALIDITY`, the folder index is reset safely
  without overwriting existing `.eml` files.
- **Customizable Filenames:** Configure filename templates, date/time formats, and field truncation (e.g.,
  `{date}-{time}_{subject:.50}`).
- **Safe Cross-Platform Naming:** Automatically sanitizes filenames, normalizes typographic Unicode punctuation (such as
  en/em dashes, curly quotes, and ellipses) to plain ASCII for easier searching, handles duplicates (`-2`, `-3`, ...),
  and respects both Linux/macOS 255-byte filename limits and Windows `MAX_PATH`.
- **In-Place Renaming:** Change your naming template later and rename existing local files via
  `--update-existing-filenames` without re-downloading.
- **Flexible Folder Filtering:** Selectively include (`-i` / `--include`) and exclude (`-e` / `--exclude`) folders using
  glob patterns.
- **Read-Only Diff Inspection:** Compare the remote mailbox against a local backup using the `diff` command to list
  `LOCAL_EXTRA`, `UNTRACKED`, `REMOTE_ONLY`, and `SIZE_MISMATCH` messages without modifying any files.
- **Progress & Verification:** Dual `tqdm` progress bars (total + current folder) and a final verification table
  comparing server counts against local `.eml` counts (`OK`, `LOCAL_EXTRA`, `MISMATCH`).
- **Resilient & Crash-Safe:** Automatically reconnects with exponential backoff on transient IMAP/network errors,
  fetches metadata in chunks to prevent server timeouts, writes `.eml` files and `.imap_index.json` atomically via
  temporary files + `os.replace()`, and persists index progress even on interruption.

## Installation

Requires Python 3.12+. The easiest way to run `mailbox-backup` without a manual installation is via `uvx` (included with
[`uv`](https://github.com/astral-sh/uv)):

```bash
uvx mailbox-backup --help
```

Alternatively, you can use `pipx run mailbox-backup`, or install it permanently via `uv tool install mailbox-backup`,
`pipx install mailbox-backup`, or `pip install mailbox-backup`.

## Usage

### List remote folders and message counts

Inspect all available remote folders (sorted alphabetically) and their message counts before running a backup:

```bash
uvx mailbox-backup list \
  --host imap.example.com \
  --user user@example.com \
  --password-file ./password.txt
```

### Back up a mailbox

```bash
uvx mailbox-backup backup \
  --host imap.example.com \
  --user user@example.com \
  --password-file ./password.txt \
  --out ./backup
```

If neither `--password` nor `--password-file` is provided, the tool will securely prompt for the password interactively.

### Custom filename format & folder filtering

```bash
uvx mailbox-backup backup \
  --host imap.example.com \
  --user user@example.com \
  --password-file ./password.txt \
  --out ./backup \
  --format "{date}-{time}_{sender}_{subject:.60}_{uid}" \
  --date-format "%Y-%m-%d" \
  --time-format "%H-%M-%S" \
  -i "INBOX" \
  -i "Archive" \
  -e "Archive/2020/*"
```

### Update existing filenames locally

If you change `--format`, `--date-format`, or `--time-format` after an initial backup, pass
`--update-existing-filenames` to rename already downloaded `.eml` files locally without re-downloading them:

```bash
uvx mailbox-backup backup \
  --host imap.example.com \
  --user user@example.com \
  --password-file ./password.txt \
  --out ./backup \
  --format "{date}_{time}_{subject:.50}" \
  --update-existing-filenames
```

### Inspect differences between server and local backup

Run `diff` to see which messages differ between the remote server and your local backup without modifying any files:

```bash
uvx mailbox-backup diff \
  --host imap.example.com \
  --user user@example.com \
  --password-file ./password.txt \
  --out ./backup \
  -e "Trash"
```

Example output:

```text
Folder: Sent
  [LOCAL_EXTRA]   UID 412      20250410-091500 Old Proposal (alice@example.com).eml
  [UNTRACKED]     manual_copy.eml
  [REMOTE_ONLY]   UID 501      (14820 bytes)
  [SIZE_MISMATCH] UID 499      20250420-163000 Invoice (billing@example.com).eml (local=1024, server=8192)

Diff summary: local_extra=1, untracked=1, remote_only=1, size_mismatch=1
```

## CLI Reference

| Option                    | Description                                                  |
| :------------------------ | :----------------------------------------------------------- |
| `--host HOST`             | IMAP server hostname (required)                              |
| `--port PORT`             | IMAP SSL port (default: `993`)                               |
| `--user USER`             | IMAP username / email address (required)                     |
| `--password PASSWORD`     | IMAP password                                                |
| `--password-file PATH`    | Path to a file containing the IMAP password                  |
| `-i`, `--include PATTERN` | Glob pattern to include folders (repeatable)                 |
| `-e`, `--exclude PATTERN` | Glob pattern to exclude folders (repeatable)                 |
| `--timeout SECONDS`       | Socket timeout in seconds (default: `60.0`)                  |
| `--retries N`             | Max reconnect retries on transient IMAP/network errors (`5`) |
| `-v`, `--verbose`         | Enable debug logging                                         |
| `--version`               | Show version and exit                                        |

### `backup` Options

| Option                        | Default                                  | Description                                                        |
| :---------------------------- | :--------------------------------------- | :----------------------------------------------------------------- |
| `--out PATH`                  | *(required)*                             | Local target directory for the backup                              |
| `--format TEMPLATE`           | `{date}-{time} {subject:.80} ({sender})` | Filename template without `.eml` extension                         |
| `--date-format FMT`           | `%Y%m%d`                                 | `strftime` format for `{date}`                                     |
| `--time-format FMT`           | `%H%M%S`                                 | `strftime` format for `{time}`                                     |
| `--delay SECONDS`             | `0.0`                                    | Optional delay between email downloads to avoid rate limits        |
| `--update-existing-filenames` | `false`                                  | Rename existing local `.eml` files to match the current `--format` |

**Available `--format` placeholders:** `{date}`, `{time}`, `{sender}`, `{recipient}`, `{subject}`, `{uid}`\
*(Use Python format specifiers like `{subject:.50}` to limit field length.)*

### `diff` Options

| Option       | Default      | Description                               |
| :----------- | :----------- | :---------------------------------------- |
| `--out PATH` | *(required)* | Local backup directory to compare against |

### Folder Filtering Rules (`-i` / `--include`, `-e` / `--exclude`)

Patterns follow `.gitignore` / `tar` semantics and work independently of the IMAP server's hierarchy delimiter (`/` or
`.`):

- If `--include` is specified, **only** matching folders (and their subfolders) are processed.
- `--exclude` is always applied after `--include`, so you can include a parent folder while excluding specific
  subfolders.
- `-e Trash` — Excludes `Trash` **and all of its subfolders** (`Trash/A`, `Trash/A/B`).
- `-e "Trash/*"` — Excludes **only the subfolders** of `Trash`, keeping `Trash` itself.
- `-i Archive -e "Archive/2020"` — Includes `Archive` and its subfolders, except `Archive/2020` and anything beneath it.
- `-e "*Spam*"` — Excludes any folder containing `Spam` and all of its subfolders.

## Verification Output

At the end of every backup run, `mailbox-backup` prints a summary table:

```text
Folder                               |  Server |   Local | Skipped | Renamed |     New | Status
--------------------------------------------------------------------------------------------------
INBOX                                |     142 |     142 |     140 |       0 |       2 | OK
Sent                                 |      58 |      60 |      58 |       0 |       0 | LOCAL_EXTRA
```

- **`OK`**: Server count and local `.eml` count match.
- **`LOCAL_EXTRA`**: More `.eml` files exist locally than on the server (e.g., messages deleted remotely remain archived
  locally). Run `mailbox-backup diff` to list the exact files.
- **`MISMATCH`**: Fewer `.eml` files exist locally than on the server (check warnings / rerun).

## License

This project is licensed under the [MIT License](LICENSE).

<!--
This README was formatted with:
uvx --with mdformat-gfm --with mdformat-dollarmath mdformat --wrap 120 README.md
-->
