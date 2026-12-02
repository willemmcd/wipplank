"""Backend interface + dispatcher + shared MIME builder."""
from abc import ABC, abstractmethod
from email.message import EmailMessage

from .filters import MailFilter
from .models import Message


class EmailBackend(ABC):
    name = "base"
    account: str | None = None

    def __init__(self):
        # human-readable notes from the last call (e.g. "no Sent copy saved")
        self.warnings: list[str] = []

    @abstractmethod
    def list_messages(self, limit: int = 20, folder: str | None = None,
                      flt: MailFilter | None = None) -> list[Message]:
        raise NotImplementedError

    @abstractmethod
    def get_message(self, msg_id: str) -> Message:
        raise NotImplementedError

    def search(self, query: str, limit: int = 20, folder: str | None = None,
               flt: MailFilter | None = None) -> list[Message]:
        return self.list_messages(limit, folder=folder,
                                  flt=(flt or MailFilter()).with_text(query))

    @abstractmethod
    def send(
        self,
        to: str,
        subject: str,
        body: str,
        attachments: list[str] | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
    ) -> Message:
        raise NotImplementedError

    def save_draft(
        self,
        to: str,
        subject: str,
        body: str,
        attachments: list[str] | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
    ) -> Message:
        """Put the message in the mailbox Drafts folder. Nothing is sent."""
        raise NotImplementedError(f"{self.name} backend cannot save server drafts")

    def list_folders(self) -> list[dict]:
        """[{name, role, flags, delimiter, selectable}]"""
        raise NotImplementedError(f"{self.name} backend has no folders")

    def folder_counts(self, folder: str) -> dict:
        raise NotImplementedError(f"{self.name} backend has no folder counts")

    def create_folder(self, name: str) -> str:
        raise NotImplementedError(f"{self.name} backend cannot create folders")

    def find_folder(self, role: str) -> str | None:
        for f in self.list_folders():
            if f.get("role") == role:
                return f["name"]
        return None

    def folder_role(self, name: str) -> str | None:
        """The role (junk, trash, ...) of the folder this name or alias means."""
        from .folders import ROLES

        found = self.list_folders()
        for f in found:
            if f["name"] == name:
                return f.get("role")
        low = (name or "").lower()
        if low in ROLES:
            return low
        for f in found:
            if f["name"].lower() == low:
                return f.get("role")
        return None

    def move(self, msg_ids: list[str], dest: str) -> dict[str, bool]:
        raise NotImplementedError(f"{self.name} backend cannot move mail")

    def archive(self, msg_ids: list[str]) -> dict[str, bool]:
        return self.move(msg_ids, "archive")

    def mark_seen(self, uids: list[str], seen: bool) -> dict[str, bool]:
        """Mark messages read (seen=True) or unread. Returns {uid: ok}."""
        raise NotImplementedError

    def mark_flagged(self, uids: list[str], flagged: bool) -> dict[str, bool]:
        """Star/unstar messages. Returns {uid: ok}."""
        raise NotImplementedError

    def get_attachments(self, msg_id: str) -> list[tuple[str, bytes]]:
        """Download attachments as (filename, bytes)."""
        raise NotImplementedError


def build_mime(
    from_addr: str,
    to: str,
    subject: str,
    body: str,
    attachments: list[str] | None = None,
    in_reply_to: str | None = None,
    references: list[str] | None = None,
    from_name: str | None = None,
) -> tuple[EmailMessage, list[str]]:
    """One RFC 5322 message for send and for drafts. Returns (msg, attachment names)."""
    import mimetypes
    from email.utils import formataddr, formatdate, make_msgid
    from pathlib import Path

    msg = EmailMessage()
    msg["From"] = formataddr((from_name, from_addr)) if from_name else from_addr
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    domain = from_addr.rsplit("@", 1)[-1] if "@" in (from_addr or "") else None
    msg["Message-ID"] = make_msgid(domain=domain)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = " ".join(references)
    msg.set_content(body)
    names: list[str] = []
    for path_str in attachments or []:
        p = Path(path_str).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"attachment not found: {path_str}")
        ctype, _ = mimetypes.guess_type(str(p))
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype,
                           filename=p.name)
        names.append(p.name)
    return msg, names


def _default_account_of(kind: str) -> str | None:
    """The account a bare `--backend imap|gmail` really uses, so the
    access policy follows it (no bypass through --backend)."""
    from . import config as cfgmod

    cfg = cfgmod.load_config()
    if kind in ("imap", "smtp", "generic") and cfg.get("imap"):
        return None  # pre-accounts legacy config, read as-is
    accounts = cfgmod.list_accounts()
    want = "gmail" if kind == "gmail" else "imap"
    default = cfgmod.get_default_account()
    if default in accounts and (accounts[default].get("type") or "imap") == want:
        return default
    for name, a in accounts.items():
        if (a.get("type") or "imap") == want:
            return name
    return None


def get_backend(kind: str = "demo", account: str | None = None) -> EmailBackend:
    kind = (kind or "demo").lower()
    if not account and kind in ("gmail", "imap", "smtp", "generic"):
        account = _default_account_of(kind)
    if account:
        from . import config as cfgmod

        acct = cfgmod.get_account(account)
        if not acct:
            raise ValueError(
                f"unknown account '{account}'. Run `wipplank account list`."
            )
        atype = (acct.get("type") or "imap").lower()
        if atype == "imap":
            from .backends_imap import ImapBackend

            return ImapBackend(account=account)
        if atype == "gmail":
            from .backends_gmail import GmailBackend

            return GmailBackend(account=account)
        raise ValueError(f"account '{account}' has unknown type '{atype}'.")
    if kind == "demo":
        from .backends_demo import DemoBackend

        return DemoBackend()
    if kind == "gmail":
        from .backends_gmail import GmailBackend

        return GmailBackend()
    if kind in ("imap", "smtp", "generic"):
        from .backends_imap import ImapBackend

        return ImapBackend()
    raise ValueError(f"unknown backend '{kind}'. Choose demo, gmail, or imap.")
