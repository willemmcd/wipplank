"""Wipplank CLI - Typer + Rich, --json everywhere for agent access."""
import json
import sys
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console
from rich.markup import escape as _escape
from rich.table import Table

from . import fun
from .backends import get_backend
from .config import PRESETS, load_config
from .filters import MailFilter, parse_when

# never print local variables in tracebacks: they can hold passwords
app = typer.Typer(help="Wipplank ✉️  no boring email allowed", rich_markup_mode="rich",
                  pretty_exceptions_show_locals=False)
auth_app = typer.Typer(help="Login / logout / status")
app.add_typer(auth_app, name="auth")

console = Console()
err_console = Console(stderr=True)

FOLDER_HELP = "Folder name or role: inbox, junk, archive, sent, drafts, trash"
WHEN_HELP = "today, yesterday, 3d, 2w or YYYY-MM-DD"


def run() -> None:
    """Console entry point: clean one-line errors instead of tracebacks."""
    try:
        app()
    except (ValueError, RuntimeError, NotImplementedError, FileNotFoundError,
            PermissionError, OSError) as e:
        err_console.print(f"[bold red]Error:[/] {_e(str(e))}")
        sys.exit(1)


def _e(value) -> str:
    """Untrusted text -> safe for Rich: control/escape/bidi chars dropped,
    markup escaped."""
    from .util import clean_text

    return _escape(clean_text(value, keep_newlines=False))


def _person_only(action: str) -> None:
    """Some changes are for a person at a terminal only (exit 3 otherwise)."""
    from . import policy

    if not policy.is_interactive():
        err_console.print(f"[bold red]Blocked: {_escape(action)} needs a person at a terminal.[/]")
        raise typer.Exit(code=3)


def _agent_files(paths, what: str) -> None:
    """Agents may attach files only from the wipplank files folder."""
    from . import policy
    from .util import files_dir, is_inside

    if not paths or policy.is_interactive():
        return
    root = files_dir()
    bad = [p for p in paths if not is_inside(Path(p), root)]
    if bad:
        err_console.print(f"[bold red]Blocked: agents may {what} only files inside {_escape(str(root))} "
                          f"(got {_escape(', '.join(bad))}).[/]")
        raise typer.Exit(code=3)


def _safe_dest(be, dest: str) -> None:
    """Trash and Junk delete or hide mail: never for agents."""
    from . import policy

    if policy.is_interactive():
        return
    role = be.folder_role(dest) if dest.lower() != "archive" else "archive"
    if role in policy.PERSON_ONLY_ROLES:
        err_console.print(f"[bold red]Blocked: moving mail to {role} deletes or hides it; "
                          "only a person can do that.[/]")
        raise typer.Exit(code=3)


def _out(data, as_json: bool):
    if as_json:
        print(json.dumps(data, indent=2))
    return data


def _table(messages, title: str = "📬 Wipplank Inbox") -> Table:
    t = Table(title=title, show_lines=False)
    t.add_column("ID", style="cyan")
    t.add_column("From", style="green")
    t.add_column("Subject", style="bold")
    t.add_column("Date", style="dim")
    for m in messages:
        dot = "● " if m.unread else "  "
        star = "★ " if m.flagged else ""
        # mail text is untrusted: escape so it cannot inject Rich markup
        t.add_row(_e(m.id), _e(m.from_), dot + star + _e(m.subject), _e(m.date))
    return t


def _warn(be) -> None:
    for w in getattr(be, "warnings", None) or []:
        err_console.print(f"[yellow]Warning:[/] {_e(str(w))}")


def _need(be, need: str, action: str) -> None:
    """Enforce the account's agent access level (see policy.py).

    A person at a terminal may always act; a send above the account level
    asks first. Anything else (agent, script, pipe) is blocked, exit 3.
    """
    from . import policy

    have = policy.backend_level(be)
    if policy.allows(have, need):
        return
    if policy.is_interactive():
        if need == "send" and not typer.confirm(
            f"Account '{be.account}' lets agents only '{have}'. Send it anyway?",
            default=False,
        ):
            raise typer.Abort()
        return
    err_console.print(
        f"[bold red]{policy.denied_message(be.account, have, need, action)}[/]")
    raise typer.Exit(code=3)


def _filter(unread=False, flagged=False, since=None, before=None, from_=None,
            to=None, subject=None, text=None) -> MailFilter:
    try:
        return MailFilter(
            text=text or "", from_=from_ or "", to=to or "", subject=subject or "",
            since=parse_when(since) if since else None,
            before=parse_when(before) if before else None,
            unread=unread, flagged=flagged,
        )
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None


@app.callback()
def main(
    ctx: typer.Context,
    backend: Optional[str] = typer.Option(
        None, "--backend", help="demo, gmail, imap (default: configured or demo)"
    ),
    account: Optional[str] = typer.Option(
        None, "--account", help="Named account (overrides --backend)"
    ),
    fun_mode: bool = typer.Option(True, "--fun/--no-fun", help="Toggle fun"),
):
    ctx.ensure_object(dict)
    # resolve default from config so `auth login` sticks
    cfg = load_config()
    if not account and not backend:
        default_acct = cfg.get("default_account")
        if default_acct and default_acct != "demo" and default_acct in cfg.get("accounts", {}):
            account = default_acct
    ctx.obj["account"] = account
    ctx.obj["backend"] = (backend or cfg.get("default_backend") or "demo").lower()
    ctx.obj["fun"] = fun_mode


def _be(ctx: typer.Context):
    acct = ctx.obj.get("account")
    if acct:
        return get_backend("demo", account=acct)
    return get_backend(ctx.obj["backend"])


def _no_cache(be, fresh: bool) -> None:
    if fresh and hasattr(be, "use_cache"):
        be.use_cache = False


@app.command()
def check(
    ctx: typer.Context,
    limit: int = typer.Option(20, "--limit", "-n"),
    folder: Optional[str] = typer.Option(None, "--folder", "-f", help=FOLDER_HELP),
    unread: bool = typer.Option(False, "--unread", help="Only unread mail"),
    flagged: bool = typer.Option(False, "--flagged", help="Only starred mail"),
    since: Optional[str] = typer.Option(None, "--since", help=WHEN_HELP),
    before: Optional[str] = typer.Option(None, "--before", help=WHEN_HELP),
    from_: Optional[str] = typer.Option(None, "--from", help="Sender contains"),
    subject: Optional[str] = typer.Option(None, "--subject", help="Subject contains"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable for agents"),
    fresh: bool = typer.Option(False, "--fresh", help="Bypass local cache"),
):
    """Check your inbox (or any folder), newest first."""
    be = _be(ctx)
    _no_cache(be, fresh)
    flt = _filter(unread, flagged, since, before, from_, None, subject)
    if ctx.obj["fun"] and not json_output:
        with console.status(fun.random_mood()):
            msgs = be.list_messages(limit, folder=folder, flt=flt)
    else:
        msgs = be.list_messages(limit, folder=folder, flt=flt)
    _out([m.to_dict() for m in msgs], json_output)
    if json_output:
        return
    if not msgs:
        fun.celebrate()
        return
    where = msgs[0].folder if msgs[0].folder and msgs[0].folder != "INBOX" else ""
    console.print(_table(msgs, f"📬 {_e(where)}" if where else "📬 Wipplank Inbox"))
    for m in msgs:
        warn = fun.boring_patrol(m.subject)
        if warn and ctx.obj["fun"]:
            console.print(f"[yellow]{_e(warn)}[/] ({_e(m.id)})")


@app.command()
def read(
    ctx: typer.Context,
    msg_id: str = typer.Argument(..., help="Message ID"),
    json_output: bool = typer.Option(False, "--json"),
    fresh: bool = typer.Option(False, "--fresh", help="Bypass local cache"),
    decrypt: bool = typer.Option(False, "--decrypt", help="Decrypt PGP body"),
):
    """Read a full email (never marks it read)."""
    be = _be(ctx)
    _no_cache(be, fresh)
    m = be.get_message(msg_id)
    pgp_note = ""
    if decrypt or not json_output:
        from . import pgp as pgpmod

        kind = pgpmod.detect(m.body)
        if kind == "signed":
            v = pgpmod.verify(m.body)
            pgp_note = ("PGP signed: VALID"
                        f" ({v['username'] or v['fingerprint']})" if v["valid"]
                        else f"PGP signed: UNVERIFIED ({v['status']})")
        elif kind == "encrypted":
            if decrypt:
                m.body = pgpmod.decrypt(m.body)
                pgp_note = "PGP decrypted."
            elif not json_output:
                pgp_note = "PGP encrypted. Re-run with --decrypt."
    d = m.to_dict()
    if pgp_note:
        d["pgp"] = pgp_note
    _out(d, json_output)
    if json_output:
        return
    console.print(f"[bold]{_e(m.subject)}[/] [dim]({_e(m.id)})[/]")
    console.print(f"[green]{_e(m.from_)}[/] → {_e(m.to)} • {_e(m.date)}")
    if m.reply_to:
        console.print(f"[dim]Reply-To: {_e(m.reply_to)}[/]")
    if m.cc:
        console.print(f"[dim]Cc: {_e(m.cc)}[/]")
    if m.attachments:
        console.print(f"[dim]Attachments: {_e(', '.join(m.attachments))}[/]")
    console.print()
    from .util import clean_text

    console.print(clean_text(m.body), markup=False, highlight=False)
    if pgp_note:
        console.print(f"\n[dim]{pgp_note}[/]")


@app.command()
def search(
    ctx: typer.Context,
    query: str = typer.Argument("", help="Text anywhere in the mail (optional with filters)"),
    limit: int = typer.Option(20, "--limit", "-n"),
    folder: Optional[str] = typer.Option(None, "--folder", "-f", help=FOLDER_HELP),
    unread: bool = typer.Option(False, "--unread"),
    flagged: bool = typer.Option(False, "--flagged"),
    since: Optional[str] = typer.Option(None, "--since", help=WHEN_HELP),
    before: Optional[str] = typer.Option(None, "--before", help=WHEN_HELP),
    from_: Optional[str] = typer.Option(None, "--from"),
    to: Optional[str] = typer.Option(None, "--to"),
    subject: Optional[str] = typer.Option(None, "--subject"),
    json_output: bool = typer.Option(False, "--json"),
    fresh: bool = typer.Option(False, "--fresh", help="Bypass local cache"),
):
    """Search emails on the server."""
    flt = _filter(unread, flagged, since, before, from_, to, subject)
    if not query and flt.is_empty():
        raise typer.BadParameter("Give a search text or at least one filter")
    be = _be(ctx)
    _no_cache(be, fresh)
    msgs = be.search(query, limit, folder=folder, flt=flt)
    _out([m.to_dict() for m in msgs], json_output)
    if json_output:
        return
    console.print(_table(msgs, "🔎 Search"))


@app.command()
def folders(
    ctx: typer.Context,
    counts: bool = typer.Option(False, "--counts", help="Add message + unread counts"),
    create: Optional[str] = typer.Option(None, "--create", help="Create a folder"),
    json_output: bool = typer.Option(False, "--json"),
):
    """List folders and the role wipplank gives each (junk, archive, ...)."""
    be = _be(ctx)
    if create:
        _need(be, "organize", "create a folder")
        name = be.create_folder(create)
        _out({"created": name}, json_output)
        if not json_output:
            console.print(f"Created folder: {name}")
        return
    found = be.list_folders()
    if counts:
        for f in found:
            if f.get("selectable", True):
                try:
                    c = be.folder_counts(f["name"])
                    f["messages"], f["unread"] = c.get("messages"), c.get("unread")
                except (ValueError, NotImplementedError):
                    pass
    _out(found, json_output)
    if json_output:
        return
    t = Table(title="📁 Folders")
    t.add_column("Folder", style="cyan")
    t.add_column("Role", style="green")
    if counts:
        t.add_column("Unread", justify="right")
        t.add_column("Total", justify="right", style="dim")
    for f in found:
        row = [_e(f["name"]), f.get("role") or ""]
        if counts:
            row += [str(f.get("unread", "")), str(f.get("messages", ""))]
        t.add_row(*row)
    console.print(t)


@app.command()
def move(
    ctx: typer.Context,
    ids: List[str] = typer.Argument(..., help="Message IDs"),
    to: str = typer.Option(..., "--to", help=FOLDER_HELP),
    json_output: bool = typer.Option(False, "--json"),
):
    """Move messages to another folder."""
    be = _be(ctx)
    _need(be, "organize", "move mail")
    _safe_dest(be, to)
    res = be.move(ids, to)
    _warn(be)
    _out({"to": to, "moved": res}, json_output)
    if not json_output:
        ok = sum(1 for v in res.values() if v)
        console.print(f"Moved {ok}/{len(res)} to {to}")
        for i, v in res.items():
            if not v:
                err_console.print(f"[yellow]Not moved:[/] {_e(i)} (stale ID or server refused)")
    if not all(res.values()):
        raise typer.Exit(code=1)


@app.command()
def archive(
    ctx: typer.Context,
    ids: List[str] = typer.Argument(..., help="Message IDs"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Move messages to the Archive folder."""
    be = _be(ctx)
    _need(be, "organize", "archive mail")
    _safe_dest(be, "archive")
    res = be.archive(ids)
    _warn(be)
    _out({"archived": res}, json_output)
    if not json_output:
        ok = sum(1 for v in res.values() if v)
        console.print(f"Archived {ok}/{len(res)}")
    if not all(res.values()):
        raise typer.Exit(code=1)


@app.command()
def triage(
    ctx: typer.Context,
    since: str = typer.Option("14d", "--since", help=f"{WHEN_HELP}, or 'any'"),
    all_mail: bool = typer.Option(False, "--all", help="Include read mail (default: unread only)"),
    limit: int = typer.Option(100, "--limit", "-n", help="Most messages per folder"),
    rules_file: Optional[str] = typer.Option(None, "--rules", help="Rules JSON (default: per account)"),
    apply_actions: bool = typer.Option(False, "--apply", help="Run each rule's 'then' actions"),
    init: bool = typer.Option(False, "--init", help="Write an example rules file and stop"),
    force: bool = typer.Option(False, "--force", help="With --init: overwrite"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Sort new mail into act / review / info / ignore with your rules."""
    from . import triage as tri

    if init:
        from . import config as cfgmod
        from .util import is_inside

        acct = ctx.obj.get("account")
        path = Path(rules_file).expanduser() if rules_file else tri.rules_path(acct)
        if force or not is_inside(path, cfgmod.CONFIG_DIR):
            _person_only("triage --init with --force or a path outside the config folder")
        wrote = tri.write_example(path, force=force)
        _out({"path": str(path), "written": wrote}, json_output)
        if not json_output:
            console.print(f"{'Wrote' if wrote else 'Kept existing'} rules file: {path}")
        return
    be = _be(ctx)
    path = Path(rules_file).expanduser() if rules_file else tri.rules_path(
        be.account or ctx.obj.get("account"))
    rules = tri.load_rules(path)
    when = None if since.strip().lower() in ("any", "all", "") else since
    flt = _filter(unread=not all_mail, since=when)
    report = tri.run(be, rules, flt, limit)
    report["rules"] = str(path)
    report["filter"] = flt.describe()
    if apply_actions:
        from . import policy

        _need(be, "organize", "triage --apply")
        report["applied"] = tri.apply(
            be, [i for i in report["items"] if i.get("then")],
            person=policy.is_interactive())
        _warn(be)
    _out(report, json_output)
    if json_output:
        return
    for s in report["skipped"]:
        err_console.print(f"[yellow]Skipped {_e(s['folder'])}:[/] {_e(s['reason'])}")
    if not report["items"]:
        console.print("Nothing new. " + ", ".join(
            f"{s['folder']}: 0" for s in report["scanned"]), markup=False)
        return
    current = None
    t = None
    for it in report["items"]:
        if it["category"] != current:
            if t is not None:
                console.print(t)
            current = it["category"]
            t = Table(title=f"{current.upper()} ({report['counts'][current]})",
                      title_justify="left")
            t.add_column("ID", style="cyan")
            t.add_column("From", style="green")
            t.add_column("Subject", style="bold")
            t.add_column("Rule", style="dim")
        where = "" if it["folder"] == "INBOX" else f"[{it['folder']}] "
        t.add_row(_e(it["id"]), _e(it["from"]), _e(where + it["subject"]), _e(it["rule"] or ""))
    if t is not None:
        console.print(t)
    for a in report.get("applied", []):
        mark_ = "ok" if a["ok"] else f"FAILED {a.get('error', '')}"
        console.print(f"[dim]{_e(a['action'])} {_e(a['id'])}: {_e(mark_)}[/]")


def _deliver(ctx, be, to_drafts: bool, json_output: bool, label: str, **kw) -> None:
    """Send, or put in the server Drafts folder. Applies the access policy."""
    _agent_files(kw.get("attachments"), "attach")
    if to_drafts:
        _need(be, "organize", "save a draft")
        m = be.save_draft(**kw)
        _out(m.to_dict(), json_output)
        _warn(be)
        if not json_output:
            console.print(f"[bold green]Saved to Drafts[/] ({_e(m.folder or 'Drafts')}, id: {_e(m.id)}). "
                          "Nothing was sent.")
        return
    _need(be, "send", label)
    warn_fun = fun.boring_patrol(kw.get("subject", ""))
    if warn_fun and ctx.obj["fun"] and not json_output:
        console.print(f"[yellow]{_e(warn_fun)}[/]")
    m = be.send(**kw)
    _out(m.to_dict(), json_output)
    _warn(be)
    if not json_output:
        suffix = f" 📎 {len(m.attachments)} attach" if m.attachments else ""
        console.print(f"[bold green]Sent![/] ✈️  to {_e(kw['to'])} (id: {_e(m.id)}){suffix}")


@app.command()
def send(
    ctx: typer.Context,
    to: str = typer.Option(..., "--to", help="Recipient"),
    subject: str = typer.Option("", "--subject", "-s"),
    body: str = typer.Option("", "--body", "-b"),
    body_file: Optional[str] = typer.Option(None, "--body-file"),
    attach: Optional[List[str]] = typer.Option(
        None, "--attach", "-a", help="Attach file (repeat for multiple)"
    ),
    template: Optional[str] = typer.Option(None, "--template", "-t"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview, do not send"),
    to_drafts: bool = typer.Option(False, "--to-drafts",
                                   help="Put it in the mailbox Drafts folder, do not send"),
    force: bool = typer.Option(False, "--force", help="Bypass attachment guard"),
    save_draft: Optional[str] = typer.Option(None, "--save-draft",
                                             help="Save as a LOCAL draft file with this name"),
    no_signature: bool = typer.Option(False, "--no-signature"),
    sign: bool = typer.Option(False, "--sign", help="PGP clearsign body"),
    gpg_key: Optional[str] = typer.Option(None, "--gpg-key", help="Key ID (default key if omitted)"),
    encrypt_to: Optional[List[str]] = typer.Option(None, "--encrypt-to", help="PGP encrypt to (repeatable)"),
    trust: bool = typer.Option(False, "--trust", help="Trust recipient keys (always-trust)"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Send an email (or --dry-run, or --to-drafts)."""
    from . import compose as comp

    if template:
        t = comp.get_template(template)
        subject = subject or comp.render(t["subject"], {"to": to})
        t_body = comp.render(t["body"], {"to": to, "subject": subject})
        body = f"{body}\n{t_body}" if body else t_body
    if body_file:
        with open(body_file) as f:
            body = f.read()
    if not body:
        raise typer.BadParameter("Provide --body, --body-file, or --template")
    if not subject:
        raise typer.BadParameter("Provide --subject (or a template with one)")
    if not no_signature:
        body = comp.apply_signature(body)
    warn = comp.needs_attachment_warning(body, attach)
    if warn and not force:
        raise typer.BadParameter(warn)
    body = _maybe_pgp(body, sign, gpg_key, encrypt_to, trust)
    if save_draft:
        p = comp.save_draft(
            save_draft,
            {"kind": "send", "to": to, "subject": subject, "body": body,
             "attachments": list(attach or [])},
        )
        console.print(f"Local draft saved: {save_draft} ({p})")
        if dry_run:
            _preview(to, subject, body, attach or [])
        return
    if dry_run:
        _out({"to": to, "subject": subject, "body": body,
              "attachments": [Path(a).name for a in (attach or [])],
              "dry_run": True}, json_output)
        if not json_output:
            _preview(to, subject, body, attach or [])
        return
    be = _be(ctx)
    _deliver(ctx, be, to_drafts, json_output, f"send mail to {to}",
             to=to, subject=subject, body=body, attachments=attach)


def _preview(to: str, subject: str, body: str, attach: list):
    console.print("[bold]--- dry run preview ---[/]")
    console.print(f"To: {to}\nSubject: {subject}\n", markup=False)
    console.print(body, markup=False, highlight=False)
    if attach:
        console.print(f"\n[dim]Attachments: {_e(', '.join(attach))}[/]")


def _maybe_pgp(body: str, sign: bool, gpg_key: Optional[str],
               encrypt_to: Optional[List[str]], trust: bool) -> str:
    if not sign and not encrypt_to:
        return body
    from . import pgp as pgpmod

    if encrypt_to:
        return pgpmod.encrypt(body, list(encrypt_to),
                              sign=gpg_key or (True if sign else None),
                              trust=trust)
    return pgpmod.sign(body, keyid=gpg_key)


@app.command()
def reply(
    ctx: typer.Context,
    msg_id: str = typer.Argument(...),
    body: str = typer.Option("", "--body", "-b", help="Your reply text above the quote"),
    body_file: Optional[str] = typer.Option(None, "--body-file"),
    to: Optional[str] = typer.Option(None, "--to", help="Override recipient"),
    attach: Optional[List[str]] = typer.Option(None, "--attach", "-a"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    to_drafts: bool = typer.Option(False, "--to-drafts",
                                   help="Put it in the mailbox Drafts folder, do not send"),
    force: bool = typer.Option(False, "--force"),
    no_quote: bool = typer.Option(False, "--no-quote"),
    sign: bool = typer.Option(False, "--sign", help="PGP clearsign body"),
    gpg_key: Optional[str] = typer.Option(None, "--gpg-key"),
    encrypt_to: Optional[List[str]] = typer.Option(None, "--encrypt-to"),
    trust: bool = typer.Option(False, "--trust"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Reply with quoting + threading headers (Reply-To wins over From)."""
    from pathlib import Path as _P

    from . import compose as comp

    be = _be(ctx)
    orig = be.get_message(msg_id)
    if body_file:
        with open(body_file) as f:
            body = f.read()
    full = f"{body}{'' if no_quote else comp.quote_body(orig)}" if body else (
        "" if no_quote else comp.quote_body(orig).lstrip()
    )
    if not full.strip():
        raise typer.BadParameter("Empty reply. Provide --body.")
    full = comp.apply_signature(full)
    dest = to or comp.reply_address(orig, "")
    if not dest:
        raise typer.BadParameter("Cannot infer recipient, pass --to")
    subject = comp.reply_subject(orig.subject)
    warn = comp.needs_attachment_warning(full, attach)
    if warn and not force:
        raise typer.BadParameter(warn)
    full = _maybe_pgp(full, sign, gpg_key, encrypt_to, trust)
    if dry_run:
        _out({"to": dest, "subject": subject, "body": full,
              "in_reply_to": orig.message_id,
              "attachments": [_P(a).name for a in (attach or [])],
              "dry_run": True}, json_output)
        if not json_output:
            _preview(dest, subject, full, attach or [])
            console.print(f"[dim]In-Reply-To: {orig.message_id or '(none)'}[/]", markup=False)
        return
    in_reply_to, refs = comp.thread_headers(orig)
    _deliver(ctx, be, to_drafts, json_output, f"reply to {dest}",
             to=dest, subject=subject, body=full, attachments=attach,
             in_reply_to=in_reply_to, references=refs)


@app.command()
def forward(
    ctx: typer.Context,
    msg_id: str = typer.Argument(...),
    to: str = typer.Option(..., "--to"),
    body: str = typer.Option("", "--body", "-b", help="Intro text above forwarded mail"),
    attach: Optional[List[str]] = typer.Option(None, "--attach", "-a"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    to_drafts: bool = typer.Option(False, "--to-drafts",
                                   help="Put it in the mailbox Drafts folder, do not send"),
    sign: bool = typer.Option(False, "--sign", help="PGP clearsign body"),
    gpg_key: Optional[str] = typer.Option(None, "--gpg-key"),
    encrypt_to: Optional[List[str]] = typer.Option(None, "--encrypt-to"),
    trust: bool = typer.Option(False, "--trust"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Forward a message."""
    from pathlib import Path as _P

    from . import compose as comp

    be = _be(ctx)
    orig = be.get_message(msg_id)
    fwd = (
        f"{body}\n\n---------- Forwarded message ----------\n"
        f"From: {orig.from_}\nDate: {orig.date}\nSubject: {orig.subject}\n\n{orig.body}"
    )
    if orig.attachments:
        fwd += f"\n\n[Original had attachments: {', '.join(orig.attachments)} — re-attach manually]"
    fwd = comp.apply_signature(fwd)
    fwd = _maybe_pgp(fwd, sign, gpg_key, encrypt_to, trust)
    subject = comp.forward_subject(orig.subject)
    if dry_run:
        _out({"to": to, "subject": subject, "body": fwd,
              "attachments": [_P(a).name for a in (attach or [])],
              "dry_run": True}, json_output)
        if not json_output:
            _preview(to, subject, fwd, attach or [])
        return
    _deliver(ctx, be, to_drafts, json_output, f"forward mail to {to}",
             to=to, subject=subject, body=fwd, attachments=attach)


@app.command("cache-clear")
def cache_clear():
    """Drop the local IMAP cache (~/.cache/wipplank/)."""
    from . import imap_cache

    imap_cache.clear()
    console.print("Cache cleared.")


@app.command()
def party():
    """Maximum fun demo."""
    fun.banner()
    fun.celebrate()


@auth_app.command("status")
def auth_status(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json"),
):
    """Show auth status."""
    from . import config as cfgmod
    from . import policy

    cfg = cfgmod.load_config()
    accounts = cfgmod.list_accounts()
    summary = {}
    for name, a in accounts.items():
        atype = a.get("type", "imap")
        if atype == "gmail":
            has_secret = bool(cfgmod.get_account_password(name))
            ident = a.get("email") or "(oauth pending)"
        else:
            user = a.get("username", "")
            has_secret = bool(cfgmod.get_account_password(name)) or bool(
                user and cfgmod.get_password(user)
            )
            ident = f"{user} @ {a.get('host')}:{a.get('port')}" if user else "(incomplete)"
        summary[name] = {"type": atype, "identity": ident, "secret_in_keyring": has_secret,
                         "agent_access": policy.account_level(name),
                         "cache": a.get("cache", "full")}
    data = {
        "active_account": ctx.obj.get("account"),
        "active_backend": ctx.obj["backend"],
        "default_account": cfg.get("default_account"),
        "accounts": summary,
    }
    _out(data, json_output)
    if json_output:
        return
    if not summary:
        console.print("No accounts. Demo mode. Run `wipplank auth login --help`")
        return
    for name, s in summary.items():
        star = "*" if name == cfg.get("default_account") else " "
        console.print(f"{star} {name} [{s['type']}] {s['identity']} "
                      f"{'secret: yes' if s['secret_in_keyring'] else 'secret: MISSING'} "
                      f"agents: {s['agent_access']} cache: {s['cache']}", markup=False)


account_app = typer.Typer(help="Manage named accounts")
app.add_typer(account_app, name="account")


@account_app.command("list")
def account_list(json_output: bool = typer.Option(False, "--json")):
    from . import config as cfgmod

    cfg = cfgmod.load_config()
    out = {"default": cfg.get("default_account"),
           "accounts": {n: {k: v for k, v in a.items() if k not in ("client_secret",)}
                        for n, a in cfgmod.list_accounts().items()}}
    _out(out, json_output)
    if not json_output:
        for n in out["accounts"]:
            star = "*" if n == out["default"] else " "
            console.print(f"{star} {n} [{out['accounts'][n].get('type')}]", markup=False)


@account_app.command("show")
def account_show(name: str = typer.Argument(...)):
    from . import config as cfgmod
    from . import policy

    a = cfgmod.get_account(name)
    if not a:
        raise typer.BadParameter(f"unknown account '{name}'")
    safe = {k: v for k, v in a.items() if k != "client_secret"}
    safe["secret_in_keyring"] = bool(cfgmod.get_account_password(name))
    safe["agent_access"] = policy.account_level(name)
    _out(safe, True)


@account_app.command("set")
def account_set(
    name: str = typer.Argument(...),
    agent_access: Optional[str] = typer.Option(
        None, "--agent-access", help="read, organize or send (what agents/scripts may do)"),
    cache: Optional[str] = typer.Option(
        None, "--cache", help="full, headers (no message text on disk) or off"),
    save_sent: Optional[bool] = typer.Option(
        None, "--save-sent/--no-save-sent", help="Keep a copy of sent mail in Sent (IMAP)"),
    from_name: Optional[str] = typer.Option(None, "--from-name", help="Display name on mail you send"),
    folder: Optional[List[str]] = typer.Option(
        None, "--folder", help="Pin a role to a folder: junk=INBOX.spam (repeatable)"),
    clear_folders: bool = typer.Option(False, "--clear-folders", help="Forget pinned folders"),
):
    """Change account settings. Raising agent access needs a person at a terminal."""
    from . import config as cfgmod
    from . import folders as fold
    from . import imap_cache
    from . import policy

    acct = cfgmod.get_account(name)
    if not acct:
        raise typer.BadParameter(f"unknown account '{name}'")
    changes: dict = {}
    cache_rank = {"off": 0, "headers": 1, "full": 2}
    # agents may only tighten (lower access, keep less on disk); all else is for a person
    if agent_access is not None:
        try:
            policy.validate(agent_access)
        except ValueError as e:
            raise typer.BadParameter(str(e)) from None
        have = policy.account_level(name)
        if policy.rank(agent_access) > policy.rank(have):
            _person_only(f"raising agent access ({have} -> {agent_access})")
            if not policy.person_confirms(
                    f"Let agents '{agent_access}' on account '{name}'?", name):
                err_console.print("Not changed.")
                raise typer.Exit(code=1)
        changes["agent_access"] = agent_access
    if cache is not None:
        if cache not in cache_rank:
            raise typer.BadParameter("cache must be full, headers or off")
        if cache_rank[cache] > cache_rank.get(acct.get("cache", "full"), 2):
            _person_only("keeping more mail text on disk (--cache)")
        changes["cache"] = cache
    if save_sent is not None or from_name is not None or folder or clear_folders:
        _person_only("changing sender name, Sent copies or folder pins")
    if save_sent is not None:
        changes["save_sent"] = save_sent
    if from_name is not None:
        changes["from_name"] = from_name or None
    if folder or clear_folders:
        pinned = {} if clear_folders else dict(acct.get("folders") or {})
        for item in folder or []:
            role, sep, fname = item.partition("=")
            role = role.strip().lower()
            if not sep or role not in fold.ROLES or role == "inbox" or not fname.strip():
                raise typer.BadParameter(
                    f"--folder wants role=name with role in junk, archive, drafts, sent, trash (got '{item}')")
            pinned[role] = fname.strip()
        changes["folders"] = pinned or None
    if not changes:
        raise typer.BadParameter("Nothing to change. See `wipplank account set --help`.")
    new = cfgmod.update_account(name, **changes)
    if "cache" in changes and changes["cache"] != "full":
        imap_cache.clear()  # drop mail text written under the old mode
    safe = {k: v for k, v in new.items() if k != "client_secret"}
    _out(safe, True)


@account_app.command("rm")
def account_rm(name: str = typer.Argument(...)):
    from . import config as cfgmod

    _person_only("removing an account")
    if not cfgmod.delete_account(name):
        raise typer.BadParameter(f"unknown account '{name}'")
    console.print(f"Deleted account: {name}")


@account_app.command("default")
def account_default(name: str = typer.Argument(...)):
    from . import config as cfgmod

    _person_only("changing the default account")
    if name != "demo" and not cfgmod.get_account(name):
        raise typer.BadParameter(f"unknown account '{name}'")
    cfg = cfgmod.load_config()
    cfg["default_account"] = name
    cfgmod.save_config(cfg)
    console.print(f"Default account: {name}")


@auth_app.command("login")
def auth_login(
    backend: str = typer.Option("imap", "--backend", help="imap or gmail"),
    account: str = typer.Option("default", "--account", help="Account name"),
    preset: Optional[str] = typer.Option(None, "--preset", help="fastmail, icloud, gmail, outlook"),
    host: Optional[str] = typer.Option(None, "--host"),
    imap_port: int = typer.Option(993, "--imap-port"),
    username: Optional[str] = typer.Option(None, "--username", "-u"),
    smtp_host: Optional[str] = typer.Option(None, "--smtp-host"),
    smtp_port: int = typer.Option(587, "--smtp-port"),
    password: Optional[str] = typer.Option(
        None, "--password", help="If omitted, you will be prompted securely"
    ),
    client_id: Optional[str] = typer.Option(None, "--client-id", help="Google OAuth client ID (gmail)"),
    client_secret: Optional[str] = typer.Option(None, "--client-secret", help="Google OAuth secret (gmail)"),
    set_default: bool = typer.Option(True, "--set-default/--no-set-default"),
    agent_access: str = typer.Option(
        "organize", "--agent-access",
        help="read, organize or send: what agents/scripts may do with this account"),
    cache: str = typer.Option("full", "--cache", help="full, headers (no message text on disk) or off"),
    from_name: Optional[str] = typer.Option(None, "--from-name", help="Display name on sent mail"),
):
    """Configure an account. Secrets go to OS keyring, never to disk."""
    from . import config as cfgmod
    from . import policy

    try:
        policy.validate(agent_access)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    if cache not in ("full", "headers", "off"):
        raise typer.BadParameter("cache must be full, headers or off")
    existing = cfgmod.get_account(account) or {}
    base = policy.account_level(account) if existing else policy.DEFAULT_NEW_ACCOUNT
    if policy.rank(agent_access) > policy.rank(base):
        _person_only(f"--agent-access {agent_access}")
        if not policy.person_confirms(
                f"Let agents '{agent_access}' on account '{account}'?", account):
            err_console.print("Not changed.")
            raise typer.Exit(code=1)
    # a re-login keeps the settings it does not name (folder pins, Sent copy, ...)
    keep = {k: v for k, v in existing.items()
            if k in ("folders", "save_sent", "from_name", "cache")}
    extra = {**keep, "agent_access": agent_access}
    if cache != "full" or "cache" not in keep:
        extra["cache"] = cache
    if from_name:
        extra["from_name"] = from_name

    if backend.lower() == "gmail":
        from .backends_gmail import oauth_login

        if not client_id:
            client_id = typer.prompt("Google OAuth client ID")
        if not client_secret:
            client_secret = typer.prompt("Google OAuth client secret", hide_input=True)
        email = oauth_login(account, client_id, client_secret, extra=extra)
        if set_default:
            cfg = cfgmod.load_config()
            cfg["default_account"] = account
            cfgmod.save_config(cfg)
        console.print(f"[bold green]Gmail connected![/] {email} (account: {account})")
        return
    if backend.lower() != "imap":
        raise typer.BadParameter("Backend must be imap or gmail")
    if preset:
        p = PRESETS.get(preset.lower())
        if not p:
            raise typer.BadParameter(f"unknown preset '{preset}'. Choose {list(PRESETS)}")
        host = host or p["host"]
        smtp_host = smtp_host or p["smtp_host"]
        imap_port = imap_port or p["port"]
        smtp_port = smtp_port or p["smtp_port"]
    if not username:
        username = typer.prompt("Email / username")
    if not host:
        host = typer.prompt("IMAP host", default="imap.fastmail.com")
    if not smtp_host:
        smtp_host = typer.prompt("SMTP host", default=host.replace("imap.", "smtp."))
    if not password:
        password = typer.prompt("Password (app-password)", hide_input=True)

    cfgmod.save_account(
        account,
        {
            "type": "imap",
            "host": host,
            "port": imap_port,
            "username": username,
            "smtp_host": smtp_host,
            "smtp_port": smtp_port,
            "from_addr": username,
            **extra,
        },
    )
    cfgmod.save_account_password(account, password)
    if set_default:
        cfg = cfgmod.load_config()
        cfg["default_account"] = account
        cfgmod.save_config(cfg)
    console.print(f"[bold green]Saved![/] account '{_e(account)}': {_e(username)} @ {_e(host)} "
                  f"(secret in keyring, agents: {agent_access}, cache: {cache})")


@auth_app.command("logout")
def auth_logout():
    """Remove IMAP config + keyring password."""
    from . import config as cfgmod

    _person_only("logging out")
    imap_cfg = cfgmod.get_imap_config()
    if imap_cfg.get("username"):
        cfgmod.delete_password(imap_cfg["username"])
    cfgmod.clear_imap_config()
    console.print("Logged out 👋 IMAP config + keyring entry cleared.")


@app.command()
def mark(
    ctx: typer.Context,
    ids: List[str] = typer.Argument(..., help="Message IDs"),
    read: bool = typer.Option(False, "--read", help="Mark read"),
    unread: bool = typer.Option(False, "--unread", help="Mark unread"),
    flag: bool = typer.Option(False, "--flag", help="Star"),
    unflag: bool = typer.Option(False, "--unflag", help="Unstar"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Mark read-state / stars. Combine: mark ID1 ID2 --read --flag."""
    if read and unread:
        raise typer.BadParameter("Pick --read or --unread, not both")
    if flag and unflag:
        raise typer.BadParameter("Pick --flag or --unflag, not both")
    if not (read or unread or flag or unflag):
        raise typer.BadParameter("Nothing to do. Pass --read/--unread/--flag/--unflag")
    be = _be(ctx)
    _need(be, "organize", "mark mail")
    out: dict = {}
    if read:
        out["read"] = be.mark_seen(ids, True)
    if unread:
        out["unread"] = be.mark_seen(ids, False)
    if flag:
        out["flagged"] = be.mark_flagged(ids, True)
    if unflag:
        out["unflagged"] = be.mark_flagged(ids, False)
    _out(out, json_output)
    if not json_output:
        console.print(f"Updated: {out}", markup=False)
    if not all(ok for res in out.values() for ok in res.values()):
        err_console.print("Some IDs were not changed (stale, moved or gone). Re-run check.")
        raise typer.Exit(code=1)


saved_app = typer.Typer(help="Named server-side searches")
app.add_typer(saved_app, name="saved")

attach_app = typer.Typer(help="Download/open attachments")
app.add_typer(attach_app, name="attach")


@saved_app.command("save")
def saved_save(name: str = typer.Argument(...), query: str = typer.Argument(...)):
    from . import compose as comp

    comp.save_search(name, query)
    console.print(f"Saved search: {name} -> {query}", markup=False)


@saved_app.command("list")
def saved_list(json_output: bool = typer.Option(False, "--json")):
    from . import compose as comp

    _out(comp.list_searches(), json_output)
    if not json_output:
        for n, q in comp.list_searches().items():
            console.print(f"- {n}: {q}", markup=False)


@saved_app.command("show")
def saved_show(name: str = typer.Argument(...)):
    from . import compose as comp

    console.print(comp.get_search(name), markup=False)


@saved_app.command("rm")
def saved_rm(name: str = typer.Argument(...)):
    from . import compose as comp

    comp.delete_search(name)
    console.print(f"Deleted saved search: {name}")


@saved_app.command("run")
def saved_run(
    ctx: typer.Context,
    name: str = typer.Argument(...),
    limit: int = typer.Option(20, "--limit", "-n"),
    json_output: bool = typer.Option(False, "--json"),
):
    from . import compose as comp

    msgs = _be(ctx).search(comp.get_search(name), limit)
    _out([m.to_dict() for m in msgs], json_output)
    if not json_output:
        console.print(_table(msgs, f"🔎 {name}"))


@attach_app.command("list")
def attach_list(
    ctx: typer.Context,
    msg_id: str = typer.Argument(...),
    json_output: bool = typer.Option(False, "--json"),
):
    """List attachment names + sizes."""
    from .util import safe_filename

    info = [
        {"name": n, "safe_name": safe_filename(n), "size": len(b)}
        for n, b in _be(ctx).get_attachments(msg_id)
    ]
    _out(info, json_output)
    if not json_output:
        if not info:
            console.print("(no attachments)")
        for i in info:
            console.print(f"- {i['name']} ({i['size']} bytes)", markup=False)


@attach_app.command("save")
def attach_save(
    ctx: typer.Context,
    msg_id: str = typer.Argument(...),
    out_dir: Optional[str] = typer.Option(
        None, "--dir", help="Destination folder (people: default '.'; agents: the files folder only)"),
    name: Optional[str] = typer.Option(None, "--name", help="Save single file matching name"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Download attachments to a folder. Names are cleaned: a file can never
    land outside --dir. Agents may only save into the wipplank files folder
    (~/Downloads/wipplank, or `files_dir` in config.json)."""
    from . import policy
    from .util import files_dir, is_inside, private_dir, safe_filename

    if policy.is_interactive():
        dest = Path(out_dir or ".").expanduser()
        dest.mkdir(parents=True, exist_ok=True)
    else:
        root = files_dir()
        dest = Path(out_dir).expanduser() if out_dir else root
        if not is_inside(dest, root):
            err_console.print(f"[bold red]Blocked: agents may save attachments only inside "
                              f"{_escape(str(root))}.[/]")
            raise typer.Exit(code=3)
        private_dir(root, tighten=False)
        dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    saved = []
    taken: set[str] = set()
    for fname, payload in _be(ctx).get_attachments(msg_id):
        if name and name not in (fname, safe_filename(fname)):
            continue
        target = dest / safe_filename(fname)
        i = 1
        while target.name in taken or target.exists():
            stem, suffix = Path(safe_filename(fname)).stem, Path(safe_filename(fname)).suffix
            target = dest / f"{stem}-{i}{suffix}"
            i += 1
        if target.resolve().parent != root:  # belt and braces
            raise ValueError(f"refusing to write outside {root}: {fname!r}")
        taken.add(target.name)
        target.write_bytes(payload)
        saved.append(str(target))
    if name and not saved:
        raise typer.BadParameter(f"no attachment named '{name}'")
    _out(saved, json_output)
    if not json_output:
        for p in saved:
            console.print(f"Saved: {p}", markup=False)


@attach_app.command("open")
def attach_open(
    ctx: typer.Context,
    msg_id: str = typer.Argument(...),
    name: Optional[str] = typer.Option(None, "--name"),
    index: int = typer.Option(0, "--index", help="Which attachment if several"),
):
    """Download to temp and open with the OS default app (people only)."""
    import subprocess
    import tempfile

    from . import policy
    from .util import safe_filename

    if not policy.is_interactive():
        # opening a stranger's file can run code (.command, .app, macros)
        err_console.print("[bold red]Blocked: attach open is for a person at a terminal. "
                          "Agents can use attach list / attach save.[/]")
        raise typer.Exit(code=3)
    parts = _be(ctx).get_attachments(msg_id)
    if name:
        parts = [(n, b) for n, b in parts if name in (n, safe_filename(n))]
    if not parts:
        raise typer.BadParameter("no matching attachment")
    fname, payload = parts[max(0, min(index, len(parts) - 1))]
    tmp = Path(tempfile.mkdtemp(prefix="wipplank-")) / safe_filename(fname)
    tmp.write_bytes(payload)
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, str(tmp)])
    console.print(f"Opened: {tmp.name}", markup=False)


template_app = typer.Typer(help="Save/list/render message templates")
app.add_typer(template_app, name="template")

signature_app = typer.Typer(help="Manage sender signature")
app.add_typer(signature_app, name="signature")

draft_app = typer.Typer(help="LOCAL drafts (files). For mailbox drafts use --to-drafts")
app.add_typer(draft_app, name="draft")


@template_app.command("save")
def template_save(
    name: str = typer.Argument(...),
    subject: str = typer.Option(..., "--subject", "-s"),
    body: str = typer.Option("", "--body", "-b"),
    body_file: Optional[str] = typer.Option(None, "--body-file"),
):
    """Save a template. Use {to} {subject} placeholders."""
    from . import compose as comp

    if body_file:
        with open(body_file) as f:
            body = f.read()
    comp.save_template(name, subject, body)
    console.print(f"Template saved: {name}")


@template_app.command("list")
def template_list(json_output: bool = typer.Option(False, "--json")):
    from . import compose as comp

    _out(comp.list_templates(), json_output)
    if not json_output:
        for n in comp.list_templates():
            console.print(f"- {n}", markup=False)


@template_app.command("show")
def template_show(name: str = typer.Argument(...)):
    from . import compose as comp

    t = comp.get_template(name)
    console.print(f"{t['subject']}\n{t['body']}", markup=False)


@template_app.command("rm")
def template_rm(name: str = typer.Argument(...)):
    from . import compose as comp

    comp.delete_template(name)
    console.print(f"Deleted template: {name}")


@signature_app.command("set")
def signature_set(text: str = typer.Argument(...)):
    from . import compose as comp

    _person_only("setting the signature on your outgoing mail")
    comp.set_signature(text)
    console.print("Signature saved.")


@signature_app.command("show")
def signature_show():
    from . import compose as comp

    console.print(comp.get_signature() or "(none)", markup=False)


@signature_app.command("clear")
def signature_clear():
    from . import compose as comp

    _person_only("clearing the signature")
    comp.clear_signature()
    console.print("Signature cleared.")


@draft_app.command("list")
def draft_list(json_output: bool = typer.Option(False, "--json")):
    from . import compose as comp

    _out(comp.list_drafts(), json_output)
    if not json_output:
        for n in comp.list_drafts():
            console.print(f"- {n}", markup=False)


@draft_app.command("show")
def draft_show(name: str = typer.Argument(...)):
    from . import compose as comp

    _out(comp.load_draft(name), True)


@draft_app.command("rm")
def draft_rm(name: str = typer.Argument(...)):
    from . import compose as comp

    comp.delete_draft(name)
    console.print(f"Deleted draft: {name}")


@draft_app.command("send")
def draft_send(
    ctx: typer.Context,
    name: str = typer.Argument(...),
    dry_run: bool = typer.Option(False, "--dry-run"),
    to_drafts: bool = typer.Option(False, "--to-drafts",
                                   help="Move it to the mailbox Drafts folder instead"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Send a saved local draft."""
    from . import compose as comp

    d = comp.load_draft(name)
    if dry_run:
        _out({**d, "dry_run": True}, json_output)
        if not json_output:
            _preview(d["to"], d["subject"], d["body"], d.get("attachments", []))
        return
    _deliver(ctx, _be(ctx), to_drafts, json_output, f"send draft to {d['to']}",
             to=d["to"], subject=d["subject"], body=d["body"],
             attachments=d.get("attachments"))
    comp.delete_draft(name)


@app.command()
def tui(ctx: typer.Context):
    """Full-screen inbox: browse, read, search, flag, compose."""
    from . import tui as _tui

    acct = ctx.obj.get("account")
    if acct:
        _tui.run("demo", account=acct)
    else:
        _tui.run(ctx.obj["backend"])


@app.command()
def mcp(
    ctx: typer.Context,
    mode: str = typer.Option(
        "read", "--mode",
        help="read (default), organize (+ mark, move, drafts) or send (+ send/reply/forward)"),
):
    """Start the MCP server. Read-only unless you pass --mode."""
    from . import mcp_server
    from . import policy

    try:
        policy.validate(mode)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    mcp_server.run(backend_kind=ctx.obj["backend"], account=ctx.obj.get("account"),
                   mode=mode)


if __name__ == "__main__":
    run()
