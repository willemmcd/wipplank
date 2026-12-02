"""Security fixes: verified TLS, agent access policy, file names, markup."""
import json
import os
import ssl
import stat

import pytest

from wipplank.cli import app


# ---------- TLS ----------

def test_imap_login_uses_verified_tls(monkeypatch):
    from wipplank import backends_imap

    seen = {}

    class FakeSSL:
        def __init__(self, host, port, ssl_context=None, timeout=None):
            seen["ctx"] = ssl_context
            seen["timeout"] = timeout

        def login(self, *a):
            return ("OK", [b""])

    monkeypatch.setattr(backends_imap.imaplib, "IMAP4_SSL", FakeSSL)
    be = backends_imap.ImapBackend(host="h", port=993, username="u", password="p",
                                   smtp_host="s", smtp_port=587)
    be._login()
    ctx = seen["ctx"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    assert seen["timeout"]


@pytest.mark.parametrize("port", [587, 465])
def test_smtp_uses_verified_tls(monkeypatch, port):
    from wipplank import backends_imap

    seen = {}

    class FakeSMTP:
        def __init__(self, host, p, context=None, timeout=None):
            seen["ctor_ctx"] = context

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            seen["starttls_ctx"] = context

        def login(self, *a):
            seen["login"] = True

        def send_message(self, msg):
            seen["msg"] = msg

    monkeypatch.setattr(backends_imap.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(backends_imap.smtplib, "SMTP_SSL", FakeSMTP)
    be = backends_imap.ImapBackend(host="h", port=993, username="u@x.org", password="p",
                                   smtp_host="s", smtp_port=port)
    be.save_sent = False
    m = be.send("t@x", "s", "b")
    ctx = seen["starttls_ctx"] if port == 587 else seen["ctor_ctx"]
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    # Date + Message-ID are always set now
    assert seen["msg"]["Date"] and seen["msg"]["Message-ID"].endswith("@x.org>")
    assert m.message_id == seen["msg"]["Message-ID"]


# ---------- agent access policy (CLI) ----------

def _imap_account(name="biz", access="organize"):
    from wipplank import config as cfgmod

    cfgmod.save_account(name, {"type": "imap", "host": "h", "port": 993,
                               "username": "u@x", "smtp_host": "s", "smtp_port": 587,
                               "agent_access": access})
    cfgmod.save_account_password(name, "pw")


@pytest.fixture()
def fake_imap_backend(monkeypatch, imap_backend):
    """Route --account biz to the FakeIMAPConn-backed backend."""
    import wipplank.cli as climod

    def _get(kind="demo", account=None):
        imap_backend.account = account or "biz"
        return imap_backend

    monkeypatch.setattr(climod, "get_backend", _get)
    return imap_backend


def test_send_blocked_for_organize_account(cli_runner, fake_imap_backend):
    _imap_account(access="organize")
    sent = []
    fake_imap_backend.send = lambda *a, **k: sent.append(a)
    r = cli_runner.invoke(app, ["--account", "biz", "send", "--to", "x@y", "-s", "s",
                                "--body", "b"])
    assert r.exit_code == 3, r.output
    assert "Blocked" in r.output and "--to-drafts" in r.output
    assert sent == []


def test_send_to_drafts_allowed_for_organize(cli_runner, fake_imap_backend):
    _imap_account(access="organize")
    r = cli_runner.invoke(app, ["--account", "biz", "send", "--to", "x@y", "-s", "Hi",
                                "--body", "b", "--to-drafts", "--json"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert out["folder"] == "INBOX.Drafts" and out["id"] == "INBOX.Drafts:900:55"
    folder, flags, raw = fake_imap_backend._fake.appended[-1]
    assert folder == "INBOX.Drafts" and "\\Draft" in flags
    assert b"Subject: Hi" in raw


def test_reply_to_drafts_threads(cli_runner, fake_imap_backend):
    _imap_account(access="organize")
    r = cli_runner.invoke(app, ["--account", "biz", "reply", "4242:2", "--body", "Ta",
                                "--to-drafts", "--json"])
    assert r.exit_code == 0, r.output
    raw = fake_imap_backend._fake.appended[-1][2]
    assert b"In-Reply-To: <p2@x>" in raw and b"Re: Party" in raw


def test_read_account_blocks_mark_and_drafts(cli_runner, fake_imap_backend):
    _imap_account(access="read")
    r = cli_runner.invoke(app, ["--account", "biz", "mark", "4242:1", "--flag"])
    assert r.exit_code == 3 and "organize" in r.output
    r = cli_runner.invoke(app, ["--account", "biz", "send", "--to", "x@y", "-s", "s",
                                "--body", "b", "--to-drafts"])
    assert r.exit_code == 3
    assert fake_imap_backend._fake.stored == [] and fake_imap_backend._fake.appended == []
    # reading still works
    r = cli_runner.invoke(app, ["--account", "biz", "check", "--json"])
    assert r.exit_code == 0


def test_person_at_terminal_confirms_send(cli_runner, fake_imap_backend, monkeypatch):
    from wipplank import policy

    _imap_account(access="organize")
    monkeypatch.setattr(policy, "is_interactive", lambda: True)
    sent = []
    fake_imap_backend.send = lambda *a, **k: sent.append(k) or __import__(
        "wipplank.models", fromlist=["Message"]).Message(id="smtp-1", from_="u@x")
    r = cli_runner.invoke(app, ["--account", "biz", "send", "--to", "x@y", "-s", "s",
                                "--body", "b"], input="n\n")
    assert r.exit_code != 0 and sent == []
    r = cli_runner.invoke(app, ["--account", "biz", "send", "--to", "x@y", "-s", "s",
                                "--body", "b"], input="y\n")
    assert r.exit_code == 0, r.output
    assert sent


def test_backend_flag_cannot_bypass_policy():
    from wipplank import policy
    from wipplank.backends import get_backend

    _imap_account(name="biz", access="read")
    be = get_backend("imap")  # no --account: must still be the 'biz' account
    assert be.account == "biz"
    assert policy.backend_level(be) == "read"


def test_legacy_account_without_key_keeps_send():
    from wipplank import config as cfgmod
    from wipplank import policy

    cfgmod.save_account("old", {"type": "imap", "username": "u"})
    assert policy.account_level("old") == "send"
    cfgmod.update_account("old", agent_access="bogus")
    assert policy.account_level("old") == "read"  # unknown -> most restrictive


def test_account_set_cannot_raise_access_from_agent(cli_runner):
    from wipplank import policy

    _imap_account(access="organize")
    r = cli_runner.invoke(app, ["account", "set", "biz", "--agent-access", "send"])
    assert r.exit_code == 3 and policy.account_level("biz") == "organize"
    r = cli_runner.invoke(app, ["account", "set", "biz", "--agent-access", "read"])
    assert r.exit_code == 0 and policy.account_level("biz") == "read"  # lowering is fine


def test_account_set_fields(cli_runner, monkeypatch):
    from wipplank import config as cfgmod
    from wipplank import policy

    _imap_account()
    r = cli_runner.invoke(app, ["account", "set", "biz", "--folder", "archive=INBOX.Trash"])
    assert r.exit_code == 3  # agents cannot re-point folder roles
    r = cli_runner.invoke(app, ["account", "set", "biz", "--cache", "headers"])
    assert r.exit_code == 0  # tightening is fine
    r = cli_runner.invoke(app, ["account", "set", "biz", "--cache", "full"])
    assert r.exit_code == 3  # loosening is not
    monkeypatch.setattr(policy, "is_interactive", lambda: True)
    r = cli_runner.invoke(app, ["account", "set", "biz", "--cache", "headers",
                                "--folder", "junk=INBOX.spam", "--from-name", "Willem",
                                "--no-save-sent"])
    assert r.exit_code == 0, r.output
    a = cfgmod.get_account("biz")
    assert a["cache"] == "headers" and a["folders"] == {"junk": "INBOX.spam"}
    assert a["from_name"] == "Willem" and a["save_sent"] is False
    r = cli_runner.invoke(app, ["account", "set", "biz", "--folder", "inbox=X"])
    assert r.exit_code != 0


def test_auth_login_send_needs_terminal(cli_runner):
    r = cli_runner.invoke(app, ["auth", "login", "--account", "n", "--host", "h",
                                "--smtp-host", "s", "--username", "u@x",
                                "--password", "pw", "--agent-access", "send"])
    assert r.exit_code == 3
    r = cli_runner.invoke(app, ["auth", "login", "--account", "n", "--host", "h",
                                "--smtp-host", "s", "--username", "u@x",
                                "--password", "pw", "--no-set-default"])
    assert r.exit_code == 0, r.output
    from wipplank import config as cfgmod

    assert cfgmod.get_account("n")["agent_access"] == "organize"  # new default


# ---------- attachments ----------

@pytest.mark.parametrize("evil", ["../../evil.sh", "/etc/passwd", "..\\..\\x.bat",
                                  ".hidden", "a\x00b.txt", ""])
def test_safe_filename(evil):
    from wipplank.util import safe_filename

    clean = safe_filename(evil)
    assert clean and "/" not in clean and "\\" not in clean and "\x00" not in clean
    assert not clean.startswith(".")


def test_attach_save_stays_in_dir(cli_runner, tmp_path, monkeypatch):
    from wipplank.backends_demo import DemoBackend

    monkeypatch.setattr(DemoBackend, "get_attachments",
                        lambda self, mid: [("../../escape.sh", b"x"), ("/abs/p.txt", b"y")])
    from wipplank.util import files_dir

    # agents: only inside the files folder
    r = cli_runner.invoke(app, ["--backend", "demo", "attach", "save", "demo-1",
                                "--dir", str(tmp_path / "elsewhere")])
    assert r.exit_code == 3 and not (tmp_path / "elsewhere").exists()
    r = cli_runner.invoke(app, ["--backend", "demo", "attach", "save", "demo-1", "--json"])
    assert r.exit_code == 0, r.output
    saved = json.loads(r.output)
    out = files_dir()
    assert sorted(os.path.basename(p) for p in saved) == ["escape.sh", "p.txt"]
    assert all(os.path.dirname(p) == str(out) for p in saved)
    assert not (tmp_path / "escape.sh").exists()


def test_attach_open_needs_a_person(cli_runner):
    r = cli_runner.invoke(app, ["--backend", "demo", "attach", "open", "demo-1"])
    assert r.exit_code == 3 and "person" in r.output


def test_local_draft_name_cannot_escape(cli_runner):
    r = cli_runner.invoke(app, ["--backend", "demo", "send", "--to", "x", "-s", "s",
                                "--body", "b", "--save-draft", "../../evil"])
    assert r.exit_code != 0


# ---------- untrusted text in the terminal ----------

def test_markup_in_subject_is_shown_not_parsed(cli_runner, monkeypatch):
    from wipplank.backends_demo import DemoBackend
    from wipplank.models import Message

    evil = Message(id="demo-9", from_="[link=https://evil.example]x[/link]",
                   subject="oops [/] [bold red]FAKE[/]", body="[/] body", folder="INBOX")
    monkeypatch.setattr(DemoBackend, "list_messages", lambda self, *a, **k: [evil])
    monkeypatch.setattr(DemoBackend, "get_message", lambda self, mid: evil)
    r = cli_runner.invoke(app, ["--backend", "demo", "--no-fun", "check"])
    assert r.exit_code == 0, r.output
    assert "[/]" in r.output and "FAKE" in r.output and "[bold" in r.output
    r = cli_runner.invoke(app, ["--backend", "demo", "read", "demo-9"])
    assert r.exit_code == 0, r.output
    assert "[link=https://evil.example]" in r.output


# ---------- files on disk ----------

def test_config_and_cache_are_owner_only():
    from wipplank import config as cfgmod
    from wipplank import imap_cache
    from wipplank.models import Message

    cfgmod.save_config({"a": 1})
    assert stat.S_IMODE(os.stat(cfgmod.CONFIG_FILE).st_mode) == 0o600
    imap_cache.put_many("h", "u", "INBOX", "1", {"1": Message(id="1:1", from_="a").to_dict()})
    assert stat.S_IMODE(os.stat(imap_cache.DB_FILE).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(imap_cache.CACHE_DIR).st_mode) == 0o700


def test_headers_cache_mode_keeps_no_text(imap_backend):
    from wipplank import imap_cache

    imap_backend.cache_mode = "headers"
    msgs = imap_backend.list_messages(10)
    assert all(m.body == "" and m.snippet == "" for m in msgs)
    specs = [a[1] for c, a in imap_backend._fake.uid_calls if c == "FETCH"]
    assert "(UID FLAGS BODY.PEEK[HEADER])" in specs  # text never downloaded for a list
    rows = imap_cache.get_many("h", "u", "INBOX", "4242", ["1", "2", "3"])
    assert rows and all(r["body"] == "" and r["_headers_only"] for r in rows.values())
    # read still gets the full text, fresh from the server
    assert imap_backend.get_message("4242:2").body.strip() == "come over"
    assert imap_cache.get_many("h", "u", "INBOX", "4242", ["2"])["2"]["body"] == ""


def test_cache_off_writes_nothing(imap_backend):
    from wipplank import imap_cache

    imap_backend.cache_mode = "off"
    imap_backend.use_cache = False
    imap_backend.list_messages(10)
    assert not imap_cache.DB_FILE.exists()
