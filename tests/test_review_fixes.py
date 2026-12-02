"""Fixes from the independent security review (2 Dec 2026)."""
import json

import pytest

from wipplank.cli import app


@pytest.fixture()
def person(monkeypatch):
    from wipplank import policy

    monkeypatch.setattr(policy, "is_interactive", lambda: True)


# ---------- terminal escape codes + bidi ----------

def test_clean_text_drops_escapes_and_bidi():
    from wipplank.util import clean_text

    evil = "a\x1b]8;;https://evil\x1b\\b\x1b]52;c;ZXZpbA==\x07c‮d\x9b31m"
    out = clean_text(evil)
    assert "\x1b" not in out and "\x07" not in out and "‮" not in out
    assert "\x9b" not in out
    assert clean_text("line1\nline2\ttab") == "line1\nline2\ttab"


def test_check_output_has_no_escape_codes(cli_runner, monkeypatch):
    from wipplank.backends_demo import DemoBackend
    from wipplank.models import Message

    evil = Message(id="demo-9", from_="x\x1b]52;c;ZXZpbA==\x07@y",
                   subject="hi \x1b]8;;https://evil\x1b\\click\x1b]8;;\x1b\\",
                   body="body \x1b[2J cleared", folder="INBOX")
    monkeypatch.setattr(DemoBackend, "list_messages", lambda self, *a, **k: [evil])
    monkeypatch.setattr(DemoBackend, "get_message", lambda self, mid: evil)
    for args in (["--no-fun", "check"], ["read", "demo-9"]):
        r = cli_runner.invoke(app, ["--backend", "demo", *args])
        assert r.exit_code == 0, r.output
        # ESC/BEL gone: what is left ("]8;;https://evil", "[2J") is inert text
        assert "\x1b" not in r.output and "\x07" not in r.output


def test_safe_filename_bidi_and_length():
    from wipplank.util import safe_filename

    assert safe_filename("invoice‮fdp.exe") == "invoicefdp.exe"
    long = safe_filename("😀" * 200 + ".pdf")
    assert long.endswith(".pdf") and len(long.encode()) <= 200


# ---------- trash / junk are person-only ----------

def test_agent_cannot_move_to_trash_or_junk(cli_runner, person, monkeypatch):
    from wipplank import policy

    monkeypatch.setattr(policy, "is_interactive", lambda: False)
    for dest in ("trash", "junk", "Trash"):
        r = cli_runner.invoke(app, ["--backend", "demo", "move", "demo-1", "--to", dest])
        assert r.exit_code == 3, (dest, r.output)
    monkeypatch.setattr(policy, "is_interactive", lambda: True)
    r = cli_runner.invoke(app, ["--backend", "demo", "move", "demo-1", "--to", "trash"])
    assert r.exit_code == 0  # a person may


def test_triage_rules_refuse_trash(imap_backend):
    from wipplank import triage as tri

    for dest in ("trash", "Trash", "junk", "spam"):
        with pytest.raises(tri.RulesError, match="Trash or Junk"):
            tri.parse_rules({"rules": [{"category": "x", "subject": "a",
                                        "then": [f"move:{dest}"]}]})
    # a rule naming the real folder passes validation but is stopped at apply time
    rules = tri.parse_rules({"folders": ["inbox"], "rules": [
        {"category": "x", "from": "boss", "then": ["move:INBOX.Trash"]}]})
    report = tri.run(imap_backend, rules, flt=None, limit=10)
    done = tri.apply(imap_backend, [i for i in report["items"] if i["then"]])
    assert done and not any(d["ok"] for d in done)
    assert all("trash" in d["error"] for d in done)
    assert not [c for c in imap_backend._fake.uid_calls if c[0] == "MOVE"]


def test_triage_apply_is_batched(demo_backend):
    from wipplank import triage as tri

    calls = []
    orig = demo_backend.mark_seen
    demo_backend.mark_seen = lambda ids, seen: calls.append(list(ids)) or orig(ids, seen)
    items = [{"id": "demo-1", "then": ["read"]}, {"id": "demo-2", "then": ["read"]}]
    done = tri.apply(demo_backend, items)
    assert calls == [["demo-1", "demo-2"]] and all(d["ok"] for d in done)


def test_rules_type_errors():
    from wipplank import triage as tri

    with pytest.raises(tri.RulesError, match="must be a list"):
        tri.parse_rules({"rules": 5})
    with pytest.raises(tri.RulesError, match="folders"):
        tri.parse_rules({"folders": 5, "rules": []})


# ---------- files agents may touch ----------

def test_agent_attachments_only_from_files_dir(cli_runner, tmp_path):
    from wipplank.util import files_dir

    secret = tmp_path / "id_ed25519"
    secret.write_text("KEY")
    r = cli_runner.invoke(app, ["--backend", "demo", "send", "--to", "x@y", "-s", "s",
                                "--body", "see attached", "-a", str(secret), "--to-drafts"])
    assert r.exit_code == 3 and "only files inside" in r.output
    ok = files_dir() / "report.pdf"
    ok.parent.mkdir(parents=True, exist_ok=True)
    ok.write_bytes(b"%PDF")
    r = cli_runner.invoke(app, ["--backend", "demo", "send", "--to", "x@y", "-s", "s",
                                "--body", "see attached", "-a", str(ok), "--to-drafts"])
    assert r.exit_code == 0, r.output


def test_triage_init_outside_config_is_person_only(cli_runner, tmp_path_factory):
    target = tmp_path_factory.mktemp("elsewhere") / "victim.json"
    r = cli_runner.invoke(app, ["--backend", "demo", "triage", "--init", "--rules", str(target)])
    assert r.exit_code == 3 and not target.exists()
    r = cli_runner.invoke(app, ["--backend", "demo", "triage", "--init"])
    assert r.exit_code == 0  # the default path inside the config folder is fine


# ---------- account changes ----------

def test_account_admin_is_person_only(cli_runner):
    from wipplank import config as cfgmod

    cfgmod.save_account("a", {"type": "imap", "username": "u"})
    cfgmod.save_account("b", {"type": "imap", "username": "v"})
    for args in (["account", "rm", "a"], ["account", "default", "b"], ["auth", "logout"],
                 ["signature", "clear"]):
        r = cli_runner.invoke(app, args)
        assert r.exit_code == 3, args
    assert "a" in cfgmod.list_accounts()


def test_raising_access_needs_typed_name(cli_runner, person):
    from wipplank import config as cfgmod
    from wipplank import policy

    cfgmod.save_account("biz", {"type": "imap", "username": "u", "agent_access": "read"})
    r = cli_runner.invoke(app, ["account", "set", "biz", "--agent-access", "send"], input="y\n")
    assert r.exit_code == 1 and policy.account_level("biz") == "read"
    r = cli_runner.invoke(app, ["account", "set", "biz", "--agent-access", "send"], input="biz\n")
    assert r.exit_code == 0 and policy.account_level("biz") == "send"


def test_relogin_cannot_raise_and_keeps_settings(cli_runner):
    from wipplank import config as cfgmod
    from wipplank import policy

    cfgmod.save_account("biz", {"type": "imap", "host": "h", "username": "u@x",
                                "agent_access": "read", "cache": "headers",
                                "folders": {"junk": "INBOX.spam"}, "save_sent": False})
    base = ["auth", "login", "--account", "biz", "--host", "h", "--smtp-host", "s",
            "--username", "u@x", "--password", "pw", "--no-set-default"]
    r = cli_runner.invoke(app, base)  # default organize > read
    assert r.exit_code == 3 and policy.account_level("biz") == "read"
    r = cli_runner.invoke(app, [*base, "--agent-access", "read"])
    assert r.exit_code == 0, r.output
    a = cfgmod.get_account("biz")
    assert a["folders"] == {"junk": "INBOX.spam"} and a["save_sent"] is False
    assert a["cache"] == "headers"


# ---------- MCP ----------

def test_mcp_blocks_trash_and_outside_attachments(monkeypatch, tmp_path):
    import sys
    import types

    from wipplank import mcp_server

    tools = {}

    class FakeMCP:
        def __init__(self, name):
            pass

        def tool(self):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    monkeypatch.setitem(sys.modules, "fastmcp", types.SimpleNamespace(FastMCP=FakeMCP))
    mcp_server.build("demo", None, "send")
    with pytest.raises(PermissionError, match="trash"):
        tools["move_emails"](["demo-1"], "trash")
    with pytest.raises(PermissionError, match="attachments must be inside"):
        tools["send_email"]("x@y", "s", "b", attachments=[str(tmp_path / "x")])


# ---------- IMAP ----------

def test_non_ascii_search_uses_literal(imap_backend):
    from wipplank.filters import MailFilter

    imap_backend.list_messages(5, flt=MailFilter(subject="café"))
    _, args = [c for c in imap_backend._fake.uid_calls if c[0] == "SEARCH"][-1]
    assert args == ("CHARSET", "UTF-8", "SUBJECT")
    assert imap_backend._fake.literal == "café".encode()


def test_partial_move_is_reported(imap_backend):
    fake = imap_backend._fake
    fake.caps = "IMAP4rev1 UIDPLUS"
    real_uid = fake.uid

    def flaky(cmd, *args):
        if cmd == "EXPUNGE":
            fake.uid_calls.append((cmd, args))
            return ("NO", [b"nope"])
        return real_uid(cmd, *args)

    fake.uid = flaky
    assert imap_backend.archive(["4242:3"]) == {"4242:3": False}
    assert imap_backend.warnings and "both folders" in imap_backend.warnings[0]
    # the \Deleted mark was taken off again, so nothing vanishes later
    assert fake.stored[-1] == ("3", "-FLAGS.SILENT", "(\\Deleted)")
