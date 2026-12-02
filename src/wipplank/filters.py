"""Mail filters shared by every backend: unread, since, from, subject, text.

One MailFilter turns into IMAP SEARCH criteria, a Gmail query, or an
in-memory match (demo backend). Dates are calendar days: IMAP SEARCH has
no time-of-day resolution, so neither do we.
"""
import re
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timedelta

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_REL = re.compile(r"^\s*(\d+)\s*([dw])\s*$", re.IGNORECASE)


def parse_when(value: str, today: date | None = None) -> date:
    """'today', 'yesterday', '3d', '2w', or 'YYYY-MM-DD' -> date."""
    today = today or date.today()
    v = (value or "").strip().lower()
    if v == "today":
        return today
    if v == "yesterday":
        return today - timedelta(days=1)
    m = _REL.match(v)
    if m:
        n = int(m.group(1))
        return today - timedelta(days=n * (7 if m.group(2) == "w" else 1))
    try:
        return datetime.strptime(v, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(
            f"cannot read date '{value}'. Use today, yesterday, 3d, 2w or YYYY-MM-DD."
        ) from None


def imap_date(d: date) -> str:
    # locale-proof: never strftime('%b')
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def imap_quote(value: str) -> str:
    """RFC 3501 quoted string. CR/LF dropped; backslash + quote escaped."""
    v = (value or "").replace("\r", " ").replace("\n", " ").replace("\x00", "")
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


@dataclass
class MailFilter:
    text: str = ""
    from_: str = ""
    to: str = ""
    subject: str = ""
    since: date | None = None
    before: date | None = None
    unread: bool = False
    flagged: bool = False

    def is_empty(self) -> bool:
        return not any(getattr(self, f.name) for f in fields(self))

    def with_text(self, text: str) -> "MailFilter":
        return replace(self, text=text or "")

    def describe(self) -> dict:
        out = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if v:
                out[f.name.rstrip("_")] = v.isoformat() if isinstance(v, date) else v
        return out

    # -- IMAP --

    def imap_search(self) -> tuple[list, bytes | None]:
        """(tokens, literal) for `UID SEARCH`. A non-ASCII term cannot go in a
        quoted string (RFC 3501 quoted = 7-bit), so it goes last as a literal
        with CHARSET UTF-8. imaplib sends one literal per command, so only one
        non-ASCII term is possible at a time."""
        wide = [(k, v) for k, v in (("FROM", self.from_), ("TO", self.to),
                                    ("SUBJECT", self.subject), ("TEXT", self.text))
                if v and not v.isascii()]
        if not wide:
            return self.imap_criteria(), None
        if len(wide) > 1:
            raise ValueError("Only one non-ASCII search term at a time (IMAP limit).")
        key, val = wide[0]
        narrow = MailFilter(**{**self.__dict__, {"FROM": "from_", "TO": "to",
                                                  "SUBJECT": "subject", "TEXT": "text"}[key]: ""})
        crit = narrow.imap_criteria()
        if crit == ["ALL"]:
            crit = []
        lit = val.replace("\x00", "").replace("\r", " ").replace("\n", " ").encode("utf-8")
        return ["CHARSET", "UTF-8", *crit, key], lit

    def imap_criteria(self) -> list:
        """Tokens for `UID SEARCH` (ASCII terms as quoted strings)."""
        out: list = []
        if self.unread:
            out.append("UNSEEN")
        if self.flagged:
            out.append("FLAGGED")
        if self.since:
            out += ["SINCE", imap_date(self.since)]
        if self.before:
            out += ["BEFORE", imap_date(self.before)]
        for key, val in (("FROM", self.from_), ("TO", self.to),
                         ("SUBJECT", self.subject), ("TEXT", self.text)):
            if val:
                out += [key, imap_quote(val)]
        return out or ["ALL"]

    def needs_utf8(self) -> bool:
        return any(not (v or "").isascii()
                   for v in (self.from_, self.to, self.subject, self.text))

    # -- Gmail --

    def gmail_query(self) -> str:
        parts = []
        if self.unread:
            parts.append("is:unread")
        if self.flagged:
            parts.append("is:starred")
        if self.since:
            parts.append(f"after:{self.since:%Y/%m/%d}")
        if self.before:
            parts.append(f"before:{self.before:%Y/%m/%d}")
        for key, val in (("from", self.from_), ("to", self.to), ("subject", self.subject)):
            if val:
                safe = val.replace('"', "")
                parts.append(f'{key}:"{safe}"')
        if self.text:
            parts.append(self.text)
        return " ".join(parts)

    # -- in memory (demo) --

    def matches(self, m) -> bool:
        def has(hay: str, needle: str) -> bool:
            return needle.lower() in (hay or "").lower()

        if self.unread and not m.unread:
            return False
        if self.flagged and not m.flagged:
            return False
        if self.from_ and not has(m.from_, self.from_):
            return False
        if self.to and not has(m.to, self.to):
            return False
        if self.subject and not has(m.subject, self.subject):
            return False
        if self.text and not (has(m.subject, self.text) or has(m.body, self.text)
                              or has(m.from_, self.text)):
            return False
        if self.since or self.before:
            d = _msg_date(m.date)
            if d is None:
                return False
            if self.since and d < self.since:
                return False
            if self.before and d >= self.before:
                return False
        return True


def _msg_date(value: str) -> date | None:
    from email.utils import parsedate_to_datetime

    if not value:
        return None
    try:
        return datetime.fromisoformat(value[:19]).date()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(value).date()
    except (TypeError, ValueError):
        return None
