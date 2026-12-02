# Wipplank — agent + contributor guide

Fun CLI for email on macOS + Linux. Human-friendly output + `--json` everywhere + MCP server.

## Stack

- Python >= 3.11, `uv`, `typer`, `rich`, `keyring`, `fastmcp` (optional)
- Layout: `src/wipplank/` package, `tests/` outside `src/`
- Must run on macOS + Linux via `uv tool install` / `uv run`

## Commands

```bash
uv sync --python 3.11 --all-extras
uv run wipplank --backend demo check   # zero-setup demo
uv run pytest                          # no network/secrets, ~4s
uv run pytest --cov=wipplank
WIPPLANK_LIVE=1 uv run pytest -m live  # real mailbox only, read-mostly
```

## Conventions

- `--backend` is a global flag: `wipplank --backend imap check` (not `check --backend`)
- Every command supports `--json` for agent access
- Message IDs are stable `UIDVALIDITY:UID` (INBOX) or `FOLDER:UIDVALIDITY:UID`; legacy plain UID resolves; stale IDs fail loud
- Reads use EXAMINE + `BODY.PEEK` — `check` never marks mail read; never send IMAP CLOSE or a bare EXPUNGE
- TLS is always verified (`backends_imap.tls_context()`); never add a way to turn it off
- Any command that changes mail or sends must call `_need(be, level, action)` in `cli.py`
  (levels in `policy.py`); every new MCP tool goes under the right mode block in `mcp_server.py`
- Mail text is untrusted: escape it before Rich markup (`_e()`), pass `Text` to Textual,
  clean attachment names with `util.safe_filename`
- Update `README.md` on every product change (commands, flags, ID format, config paths)
- Secrets: OS keyring, service `wipplank`, key `account:<name>` — never plaintext on disk,
  except Gmail OAuth `client_id`/`client_secret` (Desktop-app public client, see `SECURITY.md`)

## Tests

- CI: `.github/workflows/tests.yml` (Linux + macOS, py3.11 + 3.13). `main` takes changes only via pull request; push a branch.
- Workflows may use GitHub-made actions only, pinned to a full commit SHA (repo setting). Never `pull_request_target`; keep `permissions: contents: read`.

- Shared fixtures in `tests/conftest.py`: temp config/cache dirs + in-memory keyring (autouse)
- `live` tests opt out of isolation and skip unless `WIPPLANK_LIVE=1`
- Markers: `live` (real mailbox), `slow` (gpg keygen)
- `FakeIMAPConn` knows folders, SPECIAL-USE LIST, MOVE/UIDPLUS caps, APPEND; `FakeGmailService` knows labels + drafts
- Missing optional deps (gmail libs, textual) skip gracefully instead of failing

## History

Long-form dev log lives in `docs/DEVLOG.md` (renames, shipped milestones, backlog).
