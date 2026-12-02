"""Shared fixtures: isolated config/cache/keyring, demo backend, fakes.

Every test runs against temp dirs + in-memory keyring — nothing touches
~/.config, ~/.cache, or the real OS keychain.
"""
import pytest

from wipplank import config as cfgmod
from wipplank import imap_cache


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch, request):
    """Redirect config + cache + keyring to temp fakes.

    Live-marked tests opt out: they need real credentials + keychain.
    """
    if request.node.get_closest_marker("live"):
        yield None
        return
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", cfg_file)
    # pin pre-rename fallbacks away from the real home so brand
    # migration never leaks real data into isolated tests
    monkeypatch.setattr(cfgmod, "LEGACY_CONFIG_FILES", [tmp_path / "old-config.json"])
    monkeypatch.setattr(imap_cache, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(imap_cache, "DB_FILE", tmp_path / "cache" / "cache.sqlite")
    monkeypatch.setattr(imap_cache, "OLD_DB_FILES", [tmp_path / "old-cache.sqlite"])
    from wipplank import util

    monkeypatch.setattr(util, "DEFAULT_FILES_DIR", tmp_path / "files")

    secrets: dict[str, str] = {}

    def _set(service, key, value):
        secrets[f"{service}:{key}"] = value

    def _get(service, key):
        return secrets.get(f"{service}:{key}")

    def _del(service, key):
        secrets.pop(f"{service}:{key}", None)

    monkeypatch.setattr("keyring.set_password", _set)
    monkeypatch.setattr("keyring.get_password", _get)
    monkeypatch.setattr("keyring.delete_password", _del)
    yield tmp_path


@pytest.fixture()
def demo_backend():
    from wipplank.backends_demo import DemoBackend

    return DemoBackend()


@pytest.fixture()
def cli_runner():
    from typer.testing import CliRunner

    return CliRunner()


class FakeIMAPConn:
    """Minimal imaplib stand-in with folders.

    INBOX holds UIDs 1..3 (UIDVALIDITY 4242). Other folders come from
    `boxes`. Records every command so tests can assert on the wire.
    """

    LIST = [
        b'(\\HasNoChildren) "." INBOX',
        b'(\\HasNoChildren \\Junk) "." "INBOX.spam"',
        b'(\\HasNoChildren) "." "INBOX.Archive"',
        b'(\\HasNoChildren \\Drafts) "." "INBOX.Drafts"',
        b'(\\HasNoChildren \\Sent) "." "INBOX.Sent"',
        b'(\\HasNoChildren) "." "INBOX.Trash"',
    ]

    def __init__(self, raws: dict[str, bytes], flags: dict[str, bytes] | None = None,
                 boxes: dict[str, dict[str, bytes]] | None = None,
                 caps: str = "IMAP4rev1 MOVE UIDPLUS SPECIAL-USE"):
        self.boxes = {"INBOX": raws, **(boxes or {})}
        self.raws = raws
        self.flags = flags or {}
        self.validity = {"INBOX": "4242"}
        self.stored: list[tuple] = []
        self.uid_calls: list[tuple] = []
        self.selects: list[tuple] = []
        self.appended: list[tuple] = []
        self.closed = 0
        self.selected = None
        self.caps = caps

    # -- session --
    def login(self, *a):
        return ("OK", [b"ok"])

    def capability(self):
        return ("OK", [self.caps.encode()])

    def select(self, mailbox="INBOX", readonly=False):
        name = mailbox.strip('"')
        if name not in self.boxes:
            return ("NO", [b"Mailbox doesn't exist"])
        self.selected = name
        self.readonly = readonly
        self.selects.append((name, readonly))
        return ("OK", [str(len(self.boxes[name])).encode()])

    def response(self, code):
        if code == "UIDVALIDITY" and self.selected:
            return (code, [self.validity.get(self.selected, "777").encode()])
        return (code, [None])

    def close(self):
        self.closed += 1
        return ("OK", [b""])

    def logout(self):
        return ("BYE", [b""])

    def status(self, mailbox, query):
        name = mailbox.strip('"')
        box = self.boxes.get(name, {})
        v = self.validity.get(name, "777")
        unseen = sum(1 for u in box if b"\\Seen" not in self.flags.get(u, b""))
        return ("OK", [f'"{name}" (UIDVALIDITY {v} MESSAGES {len(box)} UNSEEN {unseen})'.encode()])

    def list(self, *a):
        return ("OK", list(self.LIST))

    def create(self, name):
        self.created = name
        return ("OK", [b"created"])

    def subscribe(self, name):
        return ("OK", [b""])

    def append(self, mailbox, flags, date_time, message):
        self.appended.append((mailbox.strip('"'), flags, message))
        return ("OK", [b"[APPENDUID 900 55] Append completed."])

    # -- commands --
    def uid(self, cmd, *args):
        self.uid_calls.append((cmd, args))
        box = self.boxes.get(self.selected or "INBOX", {})
        if cmd == "SEARCH":
            if "UID" in args:  # UID SEARCH UID <set>: only the ones that exist
                want = args[args.index("UID") + 1].split(",")
                return ("OK", [" ".join(u for u in want if u in box).encode()])
            return ("OK", [" ".join(sorted(box, key=int)).encode()])
        if cmd == "FETCH":
            uids, spec = args[0], args[1]
            if "BODY.PEEK" in spec or "RFC822" in spec:
                items = []
                for u in uids.split(","):
                    if u not in box:
                        continue
                    fl = self.flags.get(u, b"")
                    items.append(
                        (f'{u} (UID {u} FLAGS ({fl.decode()}) BODY[] {{{len(box[u])}}}'.encode(),
                         box[u])
                    )
                    items.append(b")")
                return ("OK", items or [None])
            if spec == "(FLAGS)":
                out = []
                for u in uids.split(","):
                    fl = self.flags.get(u, b"").decode()
                    out.append(f'{u} (UID {u} FLAGS ({fl}))'.encode())
                return ("OK", out)
            raise AssertionError(f"unexpected FETCH spec {spec}")
        if cmd in ("STORE", "MOVE", "COPY", "EXPUNGE") and getattr(self, "readonly", False):
            return ("NO", [b"Mailbox is read-only"])  # like a real server after EXAMINE
        if cmd == "STORE":
            self.stored.append(args)
            return ("OK", [b""])
        if cmd in ("MOVE", "COPY"):
            dest = args[1].strip('"')
            for u in args[0].split(","):
                self.boxes.setdefault(dest, {})[f"9{u}"] = box.get(u, b"")
                if cmd == "MOVE":
                    box.pop(u, None)
            return ("OK", [b""])
        if cmd == "EXPUNGE":
            for u in args[0].split(","):
                box.pop(u, None)
            return ("OK", [b""])
        raise AssertionError(f"unexpected UID {cmd}")


def make_email_bytes(from_="a@x", subject="Hi", body="hello",
                     message_id="<m1@x>") -> bytes:
    from email.message import EmailMessage

    m = EmailMessage()
    m["From"] = from_
    m["To"] = "b@x"
    m["Subject"] = subject
    m["Date"] = "Wed, 16 Sep 2026 08:25:00 +0200"
    m["Message-ID"] = message_id
    m.set_content(body)
    return m.as_bytes()


@pytest.fixture()
def imap_backend(monkeypatch):
    """ImapBackend with explicit creds (no config/keyring) + FakeIMAPConn."""
    from wipplank.backends_imap import ImapBackend

    raws = {
        "1": make_email_bytes("boss@x", "Report", "numbers", "<r1@x>"),
        "2": make_email_bytes("pal@x", "Party", "come over", "<p2@x>"),
        "3": make_email_bytes("boss@x", "Report final", "final numbers", "<r3@x>"),
    }
    spam = {"7": make_email_bytes("alerts@cloud.example", "ALARM disk", "full", "<s7@x>")}
    conn = FakeIMAPConn(raws, flags={"1": b"\\Seen"}, boxes={
        "INBOX.spam": spam, "INBOX.Archive": {}, "INBOX.Drafts": {},
        "INBOX.Sent": {}, "INBOX.Trash": {}})
    be = ImapBackend(host="h", port=993, username="u", password="p",
                     smtp_host="s", smtp_port=587)
    monkeypatch.setattr(be, "_login", lambda: conn)
    be._fake = conn  # type: ignore[attr-defined]
    return be


class FakeGmailService:
    """Chainable users().messages() fake for GmailBackend._service."""

    def __init__(self):
        self.sent: list[dict] = []
        self.modified: list[tuple] = []
        self.drafts_created: list[dict] = []
        self._last_list: dict = {}

    def users(self):
        return self._Users(self)

    class _Users:
        def __init__(self, root):
            self._root = root

        def messages(self):
            return self._root._Messages(self._root)

        def labels(self):
            return self._root._Labels(self._root)

        def drafts(self):
            return self._root._Drafts(self._root)

    class _Labels:
        def __init__(self, root):
            self._root = root

        def list(self, **kw):
            return self._root._Exec({"labels": [
                {"id": "INBOX", "name": "INBOX", "type": "system"},
                {"id": "SPAM", "name": "SPAM", "type": "system"},
                {"id": "UNREAD", "name": "UNREAD", "type": "system"},
                {"id": "Label_1", "name": "Receipts", "type": "user"},
            ]})

        def get(self, **kw):
            return self._root._Exec({"id": kw["id"], "messagesTotal": 5, "messagesUnread": 2})

    class _Drafts:
        def __init__(self, root):
            self._root = root

        def create(self, **kw):
            self._root.drafts_created.append(kw)
            return self._root._Exec({"id": "d1", "message": {"id": "gm1"}})

    class _Messages:
        def __init__(self, root):
            self._root = root

        def list(self, **kw):
            self._root._last_list = kw
            return self._root._Exec({"messages": [{"id": "g1"}, {"id": "g2"}]})

        def get(self, **kw):
            return self._root._Exec({
                "id": kw.get("id", "g1"),
                "threadId": "t1",
                "labelIds": ["INBOX", "UNREAD"],
                "snippet": "snip",
                "payload": {"headers": [
                    {"name": "From", "value": "a@b"},
                    {"name": "Subject", "value": "Hello"},
                    {"name": "Message-ID", "value": "<m@b>"},
                ]},
            })

        def send(self, **kw):
            self._root.sent.append(kw)
            return self._root._Exec({"id": "sent1"})

        def modify(self, **kw):
            self._root.modified.append((kw.get("id"), kw.get("body")))
            return self._root._Exec({})

    class _Exec:
        def __init__(self, payload):
            self._payload = payload

        def execute(self):
            return self._payload
