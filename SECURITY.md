# Security

Wipplank handles email credentials and lets agents read mail. Rules:

## Secrets
- IMAP passwords and Gmail OAuth tokens live in the OS keyring only
  (service `wipplank`, key `account:<name>`). They are never written to disk.
- `~/.config/wipplank/config.json` holds hosts, usernames, and preferences only.
  It is written atomically with owner-only permissions (file 0600, folder 0700).
- `auth status --json` / `account list --json` never emit secrets
  (`client_secret` is filtered from output). Tracebacks never print local variables.
- Known exception: Gmail OAuth Desktop-app `client_id` / `client_secret` are stored
  in `config.json` in plaintext (`src/wipplank/backends_gmail.py`). These are public
  client values, not user secrets — but they contradict the "no secrets on disk"
  shorthand, so they are called out here. Planned fix: move them to keyring.

## Transport
- IMAP and SMTP always verify TLS: certificate chain and host name. Python's
  `imaplib` and `smtplib` default to *no* verification; wipplank always passes a
  verified context (system CA store plus the `certifi` bundle). There is no switch
  to turn verification off.
- SMTP on 587 requires STARTTLS; port 465 uses implicit TLS. Plain text is refused.

## Reading never changes mail
- `check` / `read` / `search` use EXAMINE (read-only select) and `BODY.PEEK`.
- Sessions end with LOGOUT, never CLOSE (CLOSE expunges `\Deleted` mail).
- Moves use MOVE, or COPY + `UID EXPUNGE` (UIDPLUS). Never a plain EXPUNGE.
- IDs carry UIDVALIDITY. Stale or missing IDs are reported, never applied to
  another message.

## Agents (prompt injection)
Mail is written by strangers and can carry instructions aimed at an agent.
- Each account has `agent_access`: `read`, `organize` (default for new accounts)
  or `send`. It limits every caller that is not a person at an interactive
  terminal. Blocked calls exit 3.
- Raising a level needs a person at a terminal who types the account name back
  (`account set` and `auth login`). A re-login keeps settings it does not name.
- Agents never move mail to Trash or Junk (CLI, MCP, triage rules), at any level.
- Agents save attachments only into the files folder (`~/Downloads/wipplank` or
  `files_dir`) and attach files only from there, so an injected "attach
  ~/.ssh/id_ed25519" or "save into ~/Library/LaunchAgents" is refused.
- Settings that widen trust or change outgoing mail are for people only: folder
  pins, sender name, signature, Sent copies, `--cache full`, default account,
  removing an account, logout, `triage --init --force` or outside the config folder.
- Changes need full IDs (with UIDVALIDITY); bare UIDs are refused for changes.
- `--backend imap|gmail` resolves to the named account, so it cannot skip the policy.
- The MCP server is read-only unless started with `--mode organize|send`; the
  account level is checked again on each call, and the lower level wins.
- MCP results that contain mail are tagged `untrusted_content: true`.
- Limit: "a person" means an interactive terminal (stdin and stdout are TTYs).
  An agent that fakes a terminal (`script`, tmux) and types answers on purpose,
  or edits `config.json` itself, is outside what a CLI can stop. Give such
  agents file-write limits as well.

## Untrusted content on your machine
- Attachment names are cleaned to a plain basename (no folders, control or
  right-to-left characters, max 200 bytes); `attach save` can never write outside
  `--dir`. Local draft names are checked the same way.
- `attach open` (hands a stranger's file to the OS default app) only runs for a
  person at a terminal.
- Mail text shown in the terminal or TUI is cleaned of terminal escape codes
  (OSC 8 hidden links, OSC 52 clipboard writes, cursor moves) and bidi overrides,
  and escaped, so it cannot inject Rich or Textual markup either.
- The local cache (`~/.cache/wipplank/cache.sqlite`, 0600) holds message text in
  `full` mode. Use `account set NAME --cache headers` (no message text) or `off`
  for sensitive mailboxes.

## Repo hygiene
- Do not commit `.env` files, `credentials.json`, `client_secret*.json`, `*.pem`,
  `*.key`, or `*.sqlite` files. They are covered by `.gitignore`.
- To report a vulnerability, open a private security advisory on GitHub
  (or contact the maintainer) rather than filing a public issue.
