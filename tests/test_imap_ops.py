"""IMAP folders, filters, move, drafts and Sent copy against FakeIMAPConn."""
import pytest


def test_reads_use_examine_and_never_close(imap_backend):
    imap_backend.list_messages(5)
    imap_backend.get_message("4242:2")
    fake = imap_backend._fake
    assert fake.selects and all(ro for _, ro in fake.selects)  # EXAMINE
    assert fake.closed == 0  # CLOSE would expunge \Deleted mail


def test_list_junk_folder_by_role(imap_backend):
    msgs = imap_backend.list_messages(5, folder="junk")
    assert [m.id for m in msgs] == ["INBOX.spam:777:7"]
    assert msgs[0].folder == "INBOX.spam" and msgs[0].subject == "ALARM disk"
    # the id reads back from the right folder
    assert imap_backend.get_message("INBOX.spam:777:7").subject == "ALARM disk"


def test_filter_reaches_search(imap_backend):
    from datetime import date

    from wipplank.filters import MailFilter

    imap_backend.list_messages(5, flt=MailFilter(unread=True, since=date(2026, 12, 1),
                                                 from_="boss"))
    cmd, args = [c for c in imap_backend._fake.uid_calls if c[0] == "SEARCH"][-1]
    assert args == (None, "UNSEEN", "SINCE", "01-Dec-2026", "FROM", '"boss"')


def test_search_quotes_safely(imap_backend):
    imap_backend.search('x" OR ALL "')
    _, args = [c for c in imap_backend._fake.uid_calls if c[0] == "SEARCH"][-1]
    assert args == (None, "TEXT", '"x\\" OR ALL \\""')


def test_folders_and_counts(imap_backend):
    roles = {f["name"]: f["role"] for f in imap_backend.list_folders()}
    assert roles["INBOX.spam"] == "junk" and roles["INBOX.Archive"] == "archive"
    assert roles["INBOX.Drafts"] == "drafts" and roles["INBOX.Trash"] == "trash"
    c = imap_backend.folder_counts("junk")
    assert c == {"folder": "INBOX.spam", "messages": 1, "unread": 1}


def test_move_with_move_capability(imap_backend):
    res = imap_backend.move(["4242:2"], "archive")
    assert res == {"4242:2": True}
    cmd, args = [c for c in imap_backend._fake.uid_calls if c[0] == "MOVE"][-1]
    assert args == ("2", '"INBOX.Archive"')
    assert imap_backend._fake.selects[-1] == ("INBOX", False)  # SELECT, not EXAMINE


def test_move_uidplus_fallback(imap_backend):
    imap_backend._fake.caps = "IMAP4rev1 UIDPLUS"
    assert imap_backend.archive(["4242:3"]) == {"4242:3": True}
    cmds = [c for c, _ in imap_backend._fake.uid_calls]
    assert cmds[-3:] == ["COPY", "STORE", "EXPUNGE"]
    assert imap_backend._fake.uid_calls[-1][1] == ("3",)  # UID EXPUNGE of our UID only


def test_move_refuses_without_move_or_uidplus(imap_backend):
    imap_backend._fake.caps = "IMAP4rev1"
    with pytest.raises(RuntimeError, match="neither MOVE nor UIDPLUS"):
        imap_backend.move(["4242:3"], "archive")
    assert not [c for c in imap_backend._fake.uid_calls if c[0] in ("EXPUNGE", "STORE")]


def test_stale_ids_never_touched(imap_backend):
    assert imap_backend.mark_seen(["999:1"], True) == {"999:1": False}
    assert imap_backend._fake.stored == []
    assert imap_backend.move(["999:1"], "archive") == {"999:1": False}
    assert not [c for c in imap_backend._fake.uid_calls if c[0] == "MOVE"]


def test_move_drops_cache_rows(imap_backend):
    from wipplank import imap_cache

    imap_backend.list_messages(5)
    imap_backend.move(["4242:2"], "archive")
    assert "2" not in imap_cache.get_many("h", "u", "INBOX", "4242", ["1", "2", "3"])


def test_save_draft(imap_backend):
    m = imap_backend.save_draft("t@x", "Subj", "Body", in_reply_to="<r1@x>",
                                references=["<r1@x>"])
    folder, flags, raw = imap_backend._fake.appended[-1]
    assert folder == "INBOX.Drafts" and flags == "(\\Draft \\Seen)"
    assert b"In-Reply-To: <r1@x>" in raw and b"Message-ID:" in raw
    assert m.id == "INBOX.Drafts:900:55" and m.labels == ["draft"]


def test_send_keeps_sent_copy_and_warns_when_it_cannot(imap_backend, monkeypatch):
    from wipplank import backends_imap

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            pass

        def login(self, *a):
            pass

        def send_message(self, msg):
            pass

    monkeypatch.setattr(backends_imap.smtplib, "SMTP", FakeSMTP)
    imap_backend.send("t@x", "s", "b")
    assert imap_backend._fake.appended[-1][0] == "INBOX.Sent"
    assert imap_backend.warnings == []
    imap_backend._fake.LIST = [b'(\\HasNoChildren) "." INBOX']
    imap_backend._folders = None
    imap_backend.send("t@x", "s", "b")  # no Sent folder: still sent, with a warning
    assert imap_backend.warnings and "no copy saved" in imap_backend.warnings[0]


def test_references_reply_to_cc_parsed():
    from email.message import EmailMessage

    from wipplank.backends_imap import _to_message

    m = EmailMessage()
    m["From"] = "noreply@x"
    m["Reply-To"] = "help@x"
    m["Cc"] = "c@x"
    m["References"] = "<a@x> <b@x>"
    m["In-Reply-To"] = "<b@x>"
    m.set_content("hi")
    got = _to_message("1:1", m.as_bytes(), b"")
    assert got.reply_to == "help@x" and got.cc == "c@x"
    assert got.references == ["<a@x>", "<b@x>"] and got.in_reply_to == "<b@x>"


def test_reply_address_prefers_reply_to():
    from wipplank.compose import reply_address
    from wipplank.models import Message

    m = Message(id="1", from_="No Reply <noreply@x>", reply_to="Help <help@x>")
    assert reply_address(m, "") == "help@x"


def test_fetch_parser_handles_flags_after_literal():
    from wipplank.backends_imap import _parse_fetch

    data = [(b"1 (UID 5 BODY[] {3}", b"abc"), b" FLAGS (\\Seen \\Flagged))"]
    assert _parse_fetch(data) == [("5", b"\\Seen \\Flagged", b"abc")]


def test_missing_uid_reports_false(imap_backend):
    assert imap_backend.mark_seen(["4242:99"], True) == {"4242:99": False}
    assert imap_backend._fake.stored == []
    imap_backend.move(["4242:2"], "archive")
    # the old ID is gone from INBOX now: report it, do not pretend
    assert imap_backend.mark_flagged(["4242:2"], True) == {"4242:2": False}
