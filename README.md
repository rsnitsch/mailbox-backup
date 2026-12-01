# mailbox-backup

[![PyPI - Version](https://img.shields.io/pypi/v/mailbox-backup.svg)](https://pypi.org/project/mailbox-backup/)
[![Python](https://img.shields.io/badge/Python-3.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue.svg)](https://www.python.org/)
[![Tests](https://github.com/rsnitsch/mailbox-backup/actions/workflows/test.yml/badge.svg?branch=master)](https://github.com/rsnitsch/mailbox-backup/actions/workflows/test.yml)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

A fast, reliable CLI tool to back up entire IMAP mailboxes to individual `.eml` (RFC 822) files while preserving the
remote folder hierarchy.

## Features

- **Individual `.eml` files:** Saves every email as a standard `.eml` file in a mirrored local directory structure.
- **Incremental & Size-Verified:** Tracks downloaded messages per folder via `.imap_index.json`. Existing emails are
  only skipped if both the file exists and its exact byte size matches the server's `RFC822.SIZE`.
- **Customizable Filenames:** Configure filename templates, date/time formats, and field truncation (e.g.,
  `{date}-{time}_{subject:.50}`).
- **Safe Cross-Platform Naming:** Automatically sanitizes filenames, handles duplicates (`-2`, `-3`, ...), and respects
  both Linux/macOS 255-byte filename limits and Windows `MAX_PATH`.
- **In-Place Renaming:** Change your naming template later and rename existing local files via
  `--update-existing-filenames` without re-downloading.
- **Transparent Folder Exclusions:** Exclude folders using glob patterns.
- **Progress & Verification:** Dual `tqdm` progress bars (total + current folder) and a final verification table
  comparing server counts against local `.eml` counts (`OK`, `LOCAL_EXTRA`, `MISMATCH`).
- **Resilient & Crash-Safe:** Automatically reconnects with exponential backoff on transient IMAP/network errors,
  fetches metadata in chunks to prevent server timeouts, and persists `.imap_index.json` even on interruption.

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

### Custom filename format & exclusions

```bash
uvx mailbox-backup backup \
  --host imap.example.com \
  --user user@example.com \
  --password-file ./password.txt \
  --out ./backup \
  --format "{date}-{time}_{sender}_{subject:.60}_{uid}" \
  --date-format "%Y-%m-%d" \
  --time-format "%H-%M-%S" \
  -e "Trash" \
  -e "Spam" \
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

## CLI Reference

| Option                    | Description                                                  |
| :------------------------ | :----------------------------------------------------------- |
| `--host HOST`             | IMAP server hostname (required)                              |
| `--port PORT`             | IMAP SSL port (default: `993`)                               |
| `--user USER`             | IMAP username / email address (required)                     |
| `--password PASSWORD`     | IMAP password                                                |
| `--password-file PATH`    | Path to a file containing the IMAP password                  |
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

### Exclusion Rules (`-e` / `--exclude`)

Exclusions follow `.gitignore` / `tar` semantics and work independently of the IMAP server's hierarchy delimiter (`/` or
`.`):

- `-e Trash` — Excludes `Trash` **and all of its subfolders** (`Trash/A`, `Trash/A/B`).
- `-e "Trash/*"` — Excludes **only the subfolders** of `Trash`, keeping `Trash` itself.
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
  locally).
- **`MISMATCH`**: Fewer `.eml` files exist locally than on the server (check warnings / rerun).

## License

This project is licensed under the [MIT License](LICENSE).

<!--
This README was formatted with:
uvx --with mdformat-gfm --with mdformat-dollarmath mdformat --wrap 120 README.md
-->
