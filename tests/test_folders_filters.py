"""Pure helpers: IDs, folder names/roles, filters, dates."""
from datetime import date

import pytest

from wipplank import folders as fold
from wipplank.backends_imap import make_id, parse_id
from wipplank.filters import MailFilter, imap_quote, parse_when


@pytest.mark.parametrize("mid,want", [
    ("4242:1", ("INBOX", "4242", "1")),
    ("7", ("INBOX", None, "7")),
    ("INBOX.spam:99:3", ("INBOX.spam", "99", "3")),
    ("Work:2024:99:3", ("Work:2024", "99", "3")),
    ("Junk E-mail:1:2", ("Junk E-mail", "1", "2")),
])
def test_parse_id(mid, want):
    assert parse_id(mid) == want


@pytest.mark.parametrize("bad", ["", "abc", "x:y", "demo-1", ":1:2"])
def test_parse_id_rejects(bad):
    with pytest.raises(ValueError, match="bad message id"):
        parse_id(bad)


def test_make_id_round_trip():
    assert make_id("INBOX", "1", "2") == "1:2"
    assert make_id("inbox", "1", "2") == "1:2"
    assert parse_id(make_id("A:B", "1", "2")) == ("A:B", "1", "2")


@pytest.mark.parametrize("name", ["INBOX", "Entwürfe", "日本語", "A&B", "Sent Items"])
def test_mutf7_round_trip(name):
    enc = fold.encode_mutf7(name)
    assert enc.isascii()
    assert fold.decode_mutf7(enc) == name


def test_mutf7_known_values():
    assert fold.encode_mutf7("A&B") == "A&-B"
    assert fold.decode_mutf7("Entw&APw-rfe") == "Entwürfe"


def test_quote_mailbox():
    assert fold.quote_mailbox('a "b"') == '"a \\"b\\""'
    assert fold.quote_mailbox("Junk E-mail") == '"Junk E-mail"'


def test_parse_list_roles_special_use_and_names():
    data = [
        b'(\\HasNoChildren) "." INBOX',
        b'(\\HasNoChildren \\Junk) "." "INBOX.spam"',
        b'(\\HasNoChildren) "." "INBOX.Archive"',
        b'(\\HasNoChildren) "." "INBOX.Sent Items"',
        b'(\\Noselect \\HasChildren) "." "INBOX.Clients"',
        (b'(\\HasNoChildren) "/" {8}', b'Entw&APw-rfe'),
    ]
    found = {f["name"]: f for f in fold.parse_list(data)}
    assert found["INBOX"]["role"] == "inbox"
    assert found["INBOX.spam"]["role"] == "junk"          # SPECIAL-USE
    assert found["INBOX.Archive"]["role"] == "archive"    # name hint, leaf after "."
    assert found["INBOX.Sent Items"]["role"] == "sent"
    assert found["INBOX.Clients"]["selectable"] is False
    assert "Entwürfe" in found                            # literal + mUTF-7


def test_overrides_win():
    data = [b'(\\Junk) "." "INBOX.spam"', b'() "." "INBOX.Junk"']
    found = fold.parse_list(data)
    fold.assign_roles(found, {"junk": "INBOX.Junk"})
    roles = {f["name"]: f["role"] for f in found}
    assert roles == {"INBOX.spam": None, "INBOX.Junk": "junk"}


def test_resolve():
    found = fold.parse_list([b'() "." INBOX', b'(\\Junk) "." "INBOX.spam"',
                             b'() "." "INBOX.Clients"'])
    assert fold.resolve("junk", found) == "INBOX.spam"
    assert fold.resolve("inbox", found) == "INBOX"
    assert fold.resolve("inbox.clients", found) == "INBOX.Clients"
    with pytest.raises(ValueError, match="no archive folder"):
        fold.resolve("archive", found)
    with pytest.raises(ValueError, match="unknown folder"):
        fold.resolve("nope", found)


def test_parse_when():
    today = date(2026, 12, 2)
    assert parse_when("today", today) == today
    assert parse_when("yesterday", today) == date(2026, 12, 1)
    assert parse_when("3d", today) == date(2026, 11, 29)
    assert parse_when("2w", today) == date(2026, 11, 18)
    assert parse_when("2026-01-05", today) == date(2026, 1, 5)
    with pytest.raises(ValueError):
        parse_when("soon", today)


def test_imap_quote_escapes():
    assert imap_quote('a"b\\c') == '"a\\"b\\\\c"'
    assert imap_quote("a\r\nb") == '"a  b"'


def test_imap_criteria():
    f = MailFilter(unread=True, since=date(2026, 12, 1), from_="aws", subject='say "hi"')
    assert f.imap_criteria() == ["UNSEEN", "SINCE", "01-Dec-2026", "FROM", '"aws"',
                                 "SUBJECT", '"say \\"hi\\""']
    assert MailFilter().imap_criteria() == ["ALL"]
    assert MailFilter(unread=True).imap_search() == (["UNSEEN"], None)


def test_non_ascii_goes_as_literal():
    crit, lit = MailFilter(unread=True, subject="Entwürfe").imap_search()
    assert crit == ["CHARSET", "UTF-8", "UNSEEN", "SUBJECT"]  # key last, value = literal
    assert lit == "Entwürfe".encode()
    crit, lit = MailFilter(text="café").imap_search()
    assert crit == ["CHARSET", "UTF-8", "TEXT"] and lit == "café".encode()
    with pytest.raises(ValueError, match="one non-ASCII"):
        MailFilter(subject="é", from_="ü").imap_search()
    assert imap_quote("a\x00b") == '"ab"'


def test_gmail_query():
    f = MailFilter(unread=True, since=date(2026, 12, 1), from_="aws", text="disk")
    assert f.gmail_query() == 'is:unread after:2026/12/01 from:"aws" disk'


def test_in_memory_match():
    from wipplank.models import Message

    m = Message(id="1", from_="AWS <a@aws>", subject="ALARM", date="2026-12-01", unread=True)
    assert MailFilter(from_="aws", unread=True).matches(m)
    assert not MailFilter(since=date(2026, 12, 2)).matches(m)
    assert MailFilter(before=date(2026, 12, 2)).matches(m)


def test_special_use_beats_name_on_second_pass():
    # Namecheap/cPanel: INBOX.spam carries \\Junk, INBOX.Junk is just a name
    data = [b'() "." INBOX', b'(\\UnMarked) "." "INBOX.Junk"',
            b'(\\UnMarked \\Junk) "." "INBOX.spam"']
    found = fold.parse_list(data)
    fold.assign_roles(found, {})  # the backend calls it again with overrides
    roles = {f["name"]: f["role"] for f in found}
    assert roles == {"INBOX": "inbox", "INBOX.Junk": None, "INBOX.spam": "junk"}
    assert fold.resolve("junk", found) == "INBOX.spam"
