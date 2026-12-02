"""Folder helpers: IMAP modified UTF-7, LIST parsing, special-use roles.

A role is a job a folder does for us (junk, archive, drafts, sent,
trash). Servers that speak RFC 6154 SPECIAL-USE tell us; for the rest we
fall back to well-known names. Account config `folders: {role: name}`
always wins.
"""
import base64
import re

ROLES = ("inbox", "junk", "archive", "drafts", "sent", "trash")

_SPECIAL_USE = {
    "\\junk": "junk",
    "\\spam": "junk",
    "\\archive": "archive",
    "\\drafts": "drafts",
    "\\sent": "sent",
    "\\trash": "trash",
}

_NAME_HINTS = {
    "junk": {"junk", "spam", "junk e-mail", "junk email", "junk mail", "bulk mail"},
    "archive": {"archive", "archives"},
    "drafts": {"drafts", "draft"},
    "sent": {"sent", "sent items", "sent messages", "sent mail"},
    "trash": {"trash", "deleted items", "deleted messages", "bin"},
}


# -- modified UTF-7 (RFC 3501 section 5.1.3) --

def decode_mutf7(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c != "&":
            out.append(c)
            i += 1
            continue
        j = s.find("-", i)
        if j == -1:  # broken name: keep raw rather than guess
            out.append(s[i:])
            break
        if j == i + 1:
            out.append("&")
        else:
            chunk = s[i + 1:j].replace(",", "/")
            chunk += "=" * (-len(chunk) % 4)
            try:
                out.append(base64.b64decode(chunk).decode("utf-16-be"))
            except Exception:
                out.append(s[i:j + 1])
        i = j + 1
    return "".join(out)


def encode_mutf7(s: str) -> str:
    out: list[str] = []
    buf: list[str] = []

    def flush():
        if buf:
            raw = "".join(buf).encode("utf-16-be")
            b64 = base64.b64encode(raw).decode().rstrip("=").replace("/", ",")
            out.append(f"&{b64}-")
            buf.clear()

    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def quote_mailbox(name: str) -> str:
    """Wire form for SELECT/APPEND/MOVE/STATUS: encoded + always quoted."""
    enc = encode_mutf7(name)
    return '"' + enc.replace("\\", "\\\\").replace('"', '\\"') + '"'


# -- LIST parsing --

_LIST_RE = re.compile(
    r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.*)$'
)


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return re.sub(r"\\(.)", r"\1", s[1:-1])
    return s


def parse_list(data: list) -> list[dict]:
    """imaplib LIST data -> [{name, delimiter, flags, role}]."""
    out = []
    for item in data or []:
        literal = None
        if isinstance(item, tuple):
            line, literal = item[0], item[1]
        else:
            line = item
        if not isinstance(line, (bytes, str)):
            continue
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        m = _LIST_RE.match(text.strip())
        if not m:
            continue
        flags = [f for f in m.group("flags").split() if f]
        delim_raw = m.group("delim")
        delim = None if delim_raw.upper() == "NIL" else _unquote(delim_raw)
        if literal is not None:
            raw_name = literal.decode("utf-8", "replace") if isinstance(literal, bytes) else literal
        else:
            raw_name = _unquote(m.group("name"))
            # imaplib leaves "{12}" when the name came as a literal
            if re.fullmatch(r"\{\d+\}", raw_name):
                continue
        if any(f.lower() == "\\noselect" for f in flags):
            selectable = False
        else:
            selectable = True
        name = decode_mutf7(raw_name)
        out.append({"name": name, "delimiter": delim, "flags": flags,
                    "selectable": selectable, "role": None})
    assign_roles(out)
    return out


def assign_roles(folders: list[dict], overrides: dict | None = None) -> None:
    """Fill `role` on each folder: overrides > SPECIAL-USE > name hints.
    Safe to call again: roles already given stay taken."""
    taken: set[str] = {f["role"] for f in folders if f.get("role")}
    for f in folders:
        if f["name"].upper() == "INBOX":
            f["role"] = "inbox"
            taken.add("inbox")
    for f in folders:
        if f["role"]:
            continue
        for flag in f["flags"]:
            role = _SPECIAL_USE.get(flag.lower())
            if role and role not in taken:
                f["role"] = role
                taken.add(role)
                break
    for f in folders:
        if f["role"] or not f.get("selectable", True):
            continue
        leaf = f["name"]
        if f.get("delimiter"):
            leaf = leaf.split(f["delimiter"])[-1]
        leaf = leaf.strip().lower()
        for role, names in _NAME_HINTS.items():
            if role not in taken and leaf in names:
                f["role"] = role
                taken.add(role)
                break
    for role, name in (overrides or {}).items():
        for f in folders:
            if f["role"] == role and f["name"] != name:
                f["role"] = None
        for f in folders:
            if f["name"] == name:
                f["role"] = role


def resolve(name: str, folders: list[dict]) -> str:
    """User input -> real folder name. Exact name > role alias > case-insensitive."""
    if not name:
        return "INBOX"
    if name.upper() == "INBOX":
        return "INBOX"
    for f in folders:
        if f["name"] == name:
            return name
    low = name.lower()
    if low in ROLES:
        for f in folders:
            if f["role"] == low:
                return f["name"]
        raise ValueError(
            f"no {low} folder found on the server. Run `wipplank folders` and set one with "
            f"`wipplank account set <account> --folder {low}=<name>`."
        )
    hits = [f["name"] for f in folders if f["name"].lower() == low]
    if len(hits) == 1:
        return hits[0]
    raise ValueError(f"unknown folder '{name}'. Run `wipplank folders`.")
