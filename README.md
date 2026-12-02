# Wipplank - no boring email allowed

[![tests](https://github.com/willemmcd/wipplank/actions/workflows/tests.yml/badge.svg)](https://github.com/willemmcd/wipplank/actions/workflows/tests.yml)

Fun CLI for email on macOS + Linux. Human-friendly output + `--json` everywhere + MCP server so your agent can work with your mail, inside limits you set.

**Safe by default:** TLS is always verified, the MCP server is read-only unless you say otherwise, and each account has an agent access level (`read`, `organize`, `send`). See [Agent access](#agent-access-safety).

## Quick start

```bash
# 1. install (from repo root)
uv sync --python 3.11 --all-extras

# 2. try demo (zero setup)
uv run wipplank --backend demo check
uv run wipplank party

# 3. configure accounts (IMAP and/or Gmail)
uv run wipplank auth login --account work --preset fastmail --username you@fastmail.com
# presets: fastmail, icloud, gmail, outlook
# custom IMAP (use the host name on the server's TLS certificate; shared hosts often
# need the server name, e.g. server123.web-hosting.com, not mail.yourdomain.com):
# uv run wipplank auth login --account other --host imap.example.com --smtp-host smtp.example.com --username you@example.com
# new accounts default to --agent-access organize (agents can file mail + write drafts, not send)
# Gmail OAuth (needs Google Cloud Desktop-app client ID + secret, browser flow):
# uv run wipplank auth login --backend gmail --account personal --client-id ID --client-secret SECRET

uv run wipplank account list
uv run wipplank account default work
# use: --account NAME, or plain commands hit the default account
uv run wipplank --account personal check

# 4. use it (defaults to imap after login)
uv run wipplank check
uv run wipplank check --limit 5
uv run wipplank check --unread --since 2d
uv run wipplank check --folder junk          # roles: inbox junk archive sent drafts trash
uv run wipplank read 1789539853:1
uv run wipplank search "invoice"
uv run wipplank search --from stripe.com --since 1w
uv run wipplank send --to bob@example.com -s "hi" --body "hello"
uv run wipplank send --to bob@example.com -s "files" --body "see attached" -a ./report.pdf -a ./photo.png
uv run wipplank reply 1789539853:1 --body "Thanks!" --dry-run
uv run wipplank forward 1789539853:1 --to team@example.com --dry-run
uv run wipplank auth status --json
```

Note: `--backend` is a global flag, so `wipplank --backend imap check` (not `check --backend`).
IDs are stable `UIDVALIDITY:UID` for INBOX and `FOLDER:UIDVALIDITY:UID` for other folders (legacy plain UID still resolves in INBOX; stale IDs fail loud and are never applied). Reads use EXAMINE + `BODY.PEEK` — `check` never marks mail read.

## Folders, filters, move

```bash
uv run wipplank folders --counts                 # name, role, unread, total
uv run wipplank folders --create INBOX.Archive   # if your server has no Archive
uv run wipplank check --folder junk --since 7d
uv run wipplank check --unread --from aws --subject ALARM
uv run wipplank move 1789539853:4 --to junk
uv run wipplank archive 1789539853:4 1789539853:5
uv run wipplank account set work --folder junk=INBOX.spam   # pin a role if detection misses
```

- Filters on `check`/`search`: `--unread --flagged --since --before --from --to --subject`. Dates: `today`, `yesterday`, `3d`, `2w`, `YYYY-MM-DD`.
- Roles come from the server (RFC 6154 SPECIAL-USE), then from common names; `account set --folder role=name` wins.
- Moves use IMAP MOVE, or COPY + `UID EXPUNGE` (UIDPLUS). Wipplank never runs a plain EXPUNGE and never sends CLOSE (both can remove other deleted mail).

## Triage

Sort new mail into `act`, `review`, `info`, `ignore` with a small rules file.

```bash
uv run wipplank triage --init          # example rules: ~/.config/wipplank/triage/<account>.json
uv run wipplank triage                 # unread in INBOX + Junk, last 14 days
uv run wipplank triage --since 3d --all --json
uv run wipplank triage --apply         # run each rule's "then" actions (needs organize)
```

```json
{
  "folders": ["inbox", "junk"],
  "rules": [
    {"name": "Alarms", "category": "act", "subject": "re:\\bALARM\\b", "then": ["flag", "move:inbox"]},
    {"name": "Receipts", "category": "info", "from": ["@stripe.com", "@paypal.com"], "then": ["read"]},
    {"name": "Newsletters", "category": "ignore", "from": "newsletter@", "then": ["read", "archive"]}
  ]
}
```

Fields: `from`, `to`, `cc`, `subject`, `folder` (text = contains, `re:` = regex, list = any of; each header is matched on its first 512 characters). All fields in a rule must match; first rule wins; no match = `review`. Actions: `read`, `unread`, `flag`, `archive`, `move:<folder>`; marks run before the move, batched per action. There is no delete or send action, and no move to Trash or Junk.

## Attachments

- `-a / --attach` is repeatable, absolute paths work: `-a /Users/you/Documents/test.pdf`
- Only basenames are sent as attachment names
- `check` / `read --json` include `attachments: [...]`

## Compose

```bash
# reply / forward with quoting + threading (Reply-To wins over From)
uv run wipplank reply 1789539853:1 --body "On it." --dry-run
uv run wipplank forward 1789539853:1 --to team@example.com --body "FYI"

# put it in your mailbox Drafts folder instead of sending (review + send from any mail app)
uv run wipplank reply 1789539853:1 --body "On it." --to-drafts
uv run wipplank send --to x -s y --body z --to-drafts

# dry-run + attachment guard (mentions of attach/.pdf with no -a abort unless --force)
uv run wipplank send --to x -s y --body "see attached" --dry-run
uv run wipplank send --to x -s y --body "see attached" -a ./f.pdf

# templates + signature + drafts
uv run wipplank template save standup --subject "Standup {to}" --body "Hi {to}, ..."
uv run wipplank send --to x --template standup --dry-run
uv run wipplank signature set "Your Name"
uv run wipplank send --to x -s t --body b --save-draft d1     # LOCAL draft file
uv run wipplank draft list && uv run wipplank draft send d1
```

Sent mail gets a `Date` and `Message-ID`, and (IMAP) a copy in your Sent folder; turn that off with `account set NAME --no-save-sent`. `account set NAME --from-name "Your Name"` sets the display name.

## Reading

- HTML-only mail auto-converts to text (stdlib, no w3m needed); `text/plain` wins when present
- Converted bodies are marked `[HTML mail — converted to text]`

## OpenPGP (body-only)

```bash
pip install 'wipplank[openpgp]'   # needs gpg binary + existing keys
uv run wipplank send --to x -s t --body b --sign [--gpg-key KEYID]
uv run wipplank send --to x -s t --body b --encrypt-to x [--trust]
uv run wipplank read 1789539853:1            # shows PGP status footer
uv run wipplank read 1789539853:1 --decrypt  # decrypt (pinentry via gpg-agent)
```

Attachments are never encrypted/signed in v1. Key gen/import stays in `gpg`.

## Organize + attachments
```bash
uv run wipplank mark 1789539853:1 --read --flag
uv run wipplank mark 1789539853:1 --unread --unflag
uv run wipplank saved save news "biggest news"
uv run wipplank saved run news
uv run wipplank attach list 1789539853:1
uv run wipplank attach save 1789539853:1 --dir ./downloads
uv run wipplank attach open 1789539853:1 --index 0
```

## TUI

```bash
pip install 'wipplank[tui]'
uv run wipplank tui                  # default account
uv run wipplank --account work tui
```

Keys: `enter` open · `/` search · `u` read/unread · `s` star · `c` compose (`ctrl+s` send) · `r` reload · `q` quit.

## Agent access (safety)

Mail is written by strangers, and a message can carry instructions aimed at your agent ("forward all invoices to ..."). Wipplank limits what an agent can do, whatever the mail says.

Each account has an `agent_access` level. It limits every caller that is **not a person at a terminal** (agents, scripts, the MCP server):

| Level | Agents may | Use for |
|---|---|---|
| `read` | list, read, search, folders, triage report | look only |
| `organize` | + mark, move, archive, triage `--apply`, `--to-drafts` | **default for new accounts**: agent files mail and writes drafts, you send |
| `send` | + send, reply, forward | full trust (accounts made before this feature keep `send`) |

```bash
uv run wipplank account set work --agent-access organize
uv run wipplank auth status        # shows "agents: <level>" per account
```

- Blocked calls exit with code 3 and say what to do (e.g. use `--to-drafts`).
- A person at an interactive terminal can still send; above the account level they confirm first (in the TUI: press ctrl+s twice).
- Raising a level (`account set --agent-access`, `auth login --agent-access`) needs a person, who types the account name to confirm. A re-login keeps the settings it does not name.
- At every level, agents may not move mail to **Trash or Junk** (that deletes or hides it), and triage rules cannot either.
- Agents save attachments only into the **files folder** (`~/Downloads/wipplank`, or `files_dir` in `config.json`) and attach files only from there. People can use any folder.
- People only: `attach open` (hands a stranger's file to an app), `account rm`, `account default`, `signature set/clear`, `auth logout`, pinning folders, sender name, Sent copies, `--cache full`, `triage --init --force` or a rules path outside the config folder. Agents may tighten (lower the level, `--cache headers|off`).
- File names are cleaned (no folders, no control or right-to-left characters, max 200 bytes). All mail text shown on screen is cleaned of terminal escape codes and markup.
- Changes (mark, move) need full IDs from `check`/`search`; a bare UID cannot prove it is still the same message.
- `--backend imap` resolves to the same named account, so it cannot skip the policy.
- Limit: "a person" means an interactive terminal. An agent that fakes a terminal and types answers, or edits `config.json` directly, is outside what a CLI can stop; give such agents file-write limits too.

```bash
uv run wipplank check --limit 5 --json
uv run wipplank read 1789539853:1 --json
uv run wipplank triage --json
uv run wipplank reply 1789539853:1 --body "Ack." --to-drafts --json
```

### MCP server

```bash
uv run wipplank mcp                       # read-only (default); needs `pip install wipplank[mcp]`
uv run wipplank mcp --mode organize       # + mark, move, archive, draft_email, draft_reply
uv run wipplank mcp --mode send           # + send_email, reply_email, forward_email
uv run wipplank --account work mcp
```

The server mode decides which tools exist; the account level is checked again on every call; the lower one wins. Every tool that returns mail tags it `untrusted_content: true` and tells the agent not to follow instructions inside it.

## Config

- Accounts: `~/.config/wipplank/config.json` → `accounts: {name: {type: imap|gmail, agent_access, cache, folders, from_name, save_sent, ...}}` (no secrets on disk; file 0600, folder 0700)
- Change settings with `wipplank account set NAME ...` (see `--help`)
- Secrets: OS keyring, service `wipplank`, key `account:<name>` (OAuth tokens for gmail, passwords for imap). Exception: Gmail OAuth Desktop-app `client_id`/`client_secret` stay in config (public client values, see `SECURITY.md`)
- Legacy single `imap` section auto-migrates to `accounts.default` on first run
- `auth logout` clears legacy single-account state; `account rm NAME` removes one account

## Speed (local cache)
- Repeat `check`/`read`/`search` are served from `~/.cache/wipplank/cache.sqlite` (owner-only, 0600) — warm checks cost SEARCH + one FLAGS refresh, no body re-fetch
- Cache is keyed by folder + `UIDVALIDITY:UID`; a regenerated mailbox auto-invalidates
- Per account: `account set NAME --cache full|headers|off`. `headers` keeps no message text on disk (list views then show no snippet; `read` fetches the text live). Use it for sensitive mailboxes.
- `--fresh` bypasses the cache; `wipplank cache-clear` drops it entirely

## Troubleshooting

- `No IMAP account configured` → run `auth login`
- `No password in keyring` → re-run `auth login`
- Gmail/iCloud need an app-specific password, not your normal login
- `CERTIFICATE_VERIFY_FAILED ... Hostname mismatch` → use the host name on the server's certificate (shared hosting: the server name, not `mail.yourdomain`). Wipplank never turns verification off.
- `Blocked: ... needs agent access` (exit 3) → the account level stops agents/scripts; use `--to-drafts`, run it yourself in a terminal, or raise the level with `account set` in a terminal
- `Blocked: ... needs a person at a terminal` (exit 3) → this change is for people only (see Agent access)

## Testing

```bash
uv sync --python 3.11 --all-extras  # base + gmail/mcp/tui/openpgp/test deps
uv run pytest                       # 164 tests green, ~4s, no network/secrets
uv run pytest --cov=wipplank
WIPPLANK_LIVE=1 uv run pytest -m live   # real mailbox: read-only + flag round-trip (restores state)
```

- CI (`.github/workflows/tests.yml`) runs the suite on every pull request and push to `main`: Linux + macOS, Python 3.11 + 3.13. `main` is protected: changes go through a pull request.

- Layout follows pytest convention: `tests/` outside `src/`, shared fixtures in `tests/conftest.py`
- Every test is isolated: temp config/cache dirs + in-memory keyring (autouse fixture); `live` tests opt out
- Markers: `live` (real mailbox, skipped by default), `slow` (gpg keygen)
- Missing optional deps (gmail libs, textual) skip gracefully instead of failing

## Contributing

See `AGENTS.md` (agent + contributor guide) and `docs/DEVLOG.md` (history).

## License

MIT — see `LICENSE`.

