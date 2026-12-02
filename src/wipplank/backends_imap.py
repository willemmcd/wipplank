"""Real IMAP for reading + SMTP for sending. stdlib only.

Safety rules in this file:
- TLS is always verified (chain + host name). Python's imaplib and smtplib
  default to an UNVERIFIED context, so we always pass tls_context().
- Reads use EXAMINE (read-only select) + BODY.PEEK, so looking never
  changes read state.
- We end sessions with LOGOUT, never CLOSE: CLOSE silently expunges
  messages that carry \\Deleted.
- Moves use MOVE, or COPY + UID EXPUNGE (UIDPLUS). Never a bare EXPUNGE.
- Message IDs carry UIDVALIDITY; a stale ID fails loud and is never
  applied to whatever message now holds that UID.
"""
import imaplib
import re
import smtplib
import ssl
import time
import uuid
from email import policy
from email.header import decode_header
from email.parser import BytesParser

from . import config as cfgmod
from . import folders as fold
from .backends import EmailBackend, build_mime
from .filters import MailFilter
from .models import Message

INBOX = "INBOX"
CACHE_MODES = ("full", "headers", "off")
FETCH_CHUNK = 25
TIMEOUT = 30


def tls_context() -> ssl.SSLContext:
    """Verified TLS for IMAP and SMTP (chain + host name).

    The system CA store is used, plus the certifi bundle: python.org builds
    on macOS ship with no CA store at all, and must not fall back to
    "no check". If no CA is available the connection fails loud.
    """
    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return ctx


def _txt(data) -> str:
    if isinstance(data, (list, tuple)):
        return " ".join(_txt(d) for d in data if d is not None)
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return str(data or "")


# -- message IDs: "[folder:]uidvalidity:uid" (INBOX has no prefix) --

def make_id(folder: str, validity: str, uid: str) -> str:
    base = f"{validity}:{uid}"
    return base if (folder or INBOX).upper() == INBOX else f"{folder}:{base}"


def parse_id(msg_id: str) -> tuple[str, str | None, str]:
    """-> (folder, uidvalidity or None, uid). Legacy plain UID = INBOX."""
    s = (msg_id or "").strip()
    parts = s.rsplit(":", 2)
    if len(parts) == 3 and parts[0] and parts[1].isdigit() and parts[2].isdigit():
        return parts[0], parts[1], parts[2]
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return INBOX, parts[0], parts[1]
    if s.isdigit():
        return INBOX, None, s
    raise ValueError(f"bad message id '{msg_id}'. Use an ID from check/search.")


def _decode(value) -> str:
    if not value:
        return ""
    parts = decode_header(str(value))
    out = ""
    for text, enc in parts:
        if isinstance(text, bytes):
            try:
                out += text.decode(enc or "utf-8", errors="replace")
            except LookupError:
                out += text.decode("utf-8", errors="replace")
        else:
            out += text
    return out


def _body_text(msg) -> str:
    from .htmltext import html_to_text

    def _part_text(part) -> str:
        try:
            c = part.get_content()
            return c if isinstance(c, str) else ""
        except Exception:
            payload = part.get_payload(decode=True)
            if payload:
                charset = part.get_content_charset() or "utf-8"
                try:
                    return payload.decode(charset, errors="replace")
                except LookupError:
                    return payload.decode("utf-8", errors="replace")
            return ""

    if msg.is_multipart():
        html_fallback = ""
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = part.get_content_disposition()
            if disp == "attachment":
                continue
            if ctype == "text/plain":
                text = _part_text(part).strip()
                if text:
                    return text
            elif ctype == "text/html" and not html_fallback:
                html_fallback = _part_text(part)
        if html_fallback.strip():
            return "[HTML mail — converted to text]\n" + html_to_text(html_fallback)
        return ""
    try:
        c = msg.get_content()
        text = c if isinstance(c, str) else str(c)
    except Exception:
        payload = msg.get_payload(decode=True)
        if payload:
            text = payload.decode(errors="replace")
        else:
            return str(msg.get_payload())
    if msg.get_content_type() == "text/html" and text.strip():
        return "[HTML mail — converted to text]\n" + html_to_text(text)
    return text


def _to_message(msg_id: str, raw: bytes, flags: bytes = b"", folder: str = INBOX) -> Message:
    parsed = BytesParser(policy=policy.default).parsebytes(raw)
    body = _body_text(parsed)
    attachments: list[str] = []
    try:
        if parsed.is_multipart():
            for part in parsed.walk():
                if part.get_content_disposition() == "attachment":
                    attachments.append(str(part.get_filename() or "unnamed"))
    except Exception:
        pass
    refs = _decode(parsed["references"]).split() if parsed["references"] else []
    return Message(
        id=msg_id,
        from_=_decode(parsed["from"]),
        to=_decode(parsed["to"]),
        subject=_decode(parsed["subject"]) or "(no subject)",
        snippet=body[:120].replace("\n", " "),
        body=body,
        date=str(parsed["date"] or ""),
        unread=b"\\Seen" not in flags,
        flagged=b"\\Flagged" in flags,
        attachments=attachments,
        message_id=str(parsed["Message-ID"] or "").strip(),
        in_reply_to=str(parsed["In-Reply-To"] or "").strip(),
        references=refs,
        folder=folder,
        cc=_decode(parsed["cc"]),
        reply_to=_decode(parsed["reply-to"]),
    )


def _parse_fetch(data) -> list[tuple[str, bytes, bytes]]:
    """imaplib FETCH data -> [(uid, flags, raw)]. FLAGS may come before or
    after the literal, so trailing bytes are folded into the record."""
    recs: list[list[bytes]] = []
    cur = None
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2:
            meta = item[0] if isinstance(item[0], bytes) else b""
            raw = item[1] if isinstance(item[1], bytes) else b""
            cur = [meta, raw]
            recs.append(cur)
        elif isinstance(item, bytes) and cur is not None:
            cur[0] += b" " + item
    out = []
    for meta, raw in recs:
        text = meta.decode(errors="replace")
        m = re.search(r"UID\s+(\d+)", text)
        if not m or not raw:
            continue
        f = re.search(r"FLAGS\s*\(([^)]*)\)", text)
        out.append((m.group(1), (f.group(1) if f else "").encode(), raw))
    return out


class ImapBackend(EmailBackend):
    name = "imap"

    def __init__(
        self,
        host=None,
        port=None,
        username=None,
        password=None,
        smtp_host=None,
        smtp_port=None,
        account: str | None = None,
    ):
        super().__init__()
        if account:
            acct = cfgmod.get_account(account)
            if not acct:
                raise SystemExit(
                    f"No account '{account}'. Run `wipplank account list`."
                )
            if acct.get("type", "imap") != "imap":
                raise SystemExit(f"Account '{account}' is not an IMAP account.")
            stored = acct
            self.account = account
            resolved_user = username or stored.get("username")
            self.password = password or (
                cfgmod.get_account_password(account) if resolved_user else None
            )
        else:
            stored = cfgmod.get_imap_config() if not (host and username) else {}
            self.account = None
            resolved_user = username or stored.get("username")
            self.password = password or (
                cfgmod.get_password(resolved_user) if resolved_user else None
            )
        self.host = host or stored.get("host")
        self.port = int(port or stored.get("port", 993))
        self.username = resolved_user
        self.smtp_host = smtp_host or stored.get("smtp_host")
        self.smtp_port = int(smtp_port or stored.get("smtp_port", 587))
        self.from_addr = stored.get("from_addr") or self.username
        self.from_name = stored.get("from_name") or None

        if not self.host or not self.username:
            raise SystemExit(
                "No IMAP account configured. Run:\n"
                "  wipplank auth login --backend imap --preset fastmail --username you@fastmail.com\n"
                "Presets: fastmail, icloud, gmail, outlook"
            )
        if not self.password:
            raise SystemExit(
                f"No password in keyring for {self.username}. Run:\n"
                f"  wipplank auth login --backend imap --username {self.username}"
            )
        self.mailbox = INBOX
        mode = stored.get("cache", "full")
        self.cache_mode = mode if mode in CACHE_MODES else "headers"
        self.use_cache = self.cache_mode != "off"
        self.save_sent = bool(stored.get("save_sent", True))
        self.folder_overrides = dict(stored.get("folders") or {})
        self._folders: list[dict] | None = None

    # -- session --

    def _login(self):
        conn = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=tls_context(),
                                 timeout=TIMEOUT)
        conn.login(self.username, self.password)
        return conn

    def _connect(self, folder: str | None = None, readonly: bool = True):
        conn = self._login()
        self._select(conn, folder or self.mailbox, readonly)
        return conn

    @staticmethod
    def _done(conn) -> None:
        # LOGOUT only. CLOSE would expunge \Deleted mail as a side effect.
        try:
            conn.logout()
        except Exception:
            pass

    def _select(self, conn, folder: str, readonly: bool = True) -> None:
        wire = INBOX if folder.upper() == INBOX else fold.quote_mailbox(folder)
        typ, data = conn.select(wire, readonly=readonly)
        if typ != "OK":
            raise ValueError(f"cannot open folder '{folder}': {_txt(data)}")
        conn._wp_folder = folder
        validity = None
        try:
            _, vals = conn.response("UIDVALIDITY")
            if vals and vals[-1]:
                validity = _txt(vals[-1]).strip()
        except Exception:
            pass
        conn._wp_validity = validity if validity and validity.isdigit() else None

    def _uidvalidity(self, conn) -> str:
        cached = getattr(conn, "_wp_validity", None)
        if cached:
            return cached
        folder = getattr(conn, "_wp_folder", self.mailbox)
        wire = INBOX if folder.upper() == INBOX else fold.quote_mailbox(folder)
        try:
            typ, data = conn.status(wire, "(UIDVALIDITY)")
            if typ == "OK" and data and data[0]:
                m = re.search(r"UIDVALIDITY\s+(\d+)", _txt(data[0]))
                if m:
                    conn._wp_validity = m.group(1)
                    return m.group(1)
        except Exception:
            pass
        return "0"

    def _caps(self, conn) -> set[str]:
        cached = getattr(conn, "_wp_caps", None)
        if cached is not None:
            return cached
        caps: set[str] = set()
        try:
            typ, data = conn.capability()
            if typ == "OK" and data:
                caps = {c.upper() for c in _txt(data[0]).split()}
        except Exception:
            pass
        if not caps:
            caps = {str(c).upper() for c in getattr(conn, "capabilities", ())}
        conn._wp_caps = caps
        return caps

    def _check_validity(self, conn, msg_id: str, want: str | None) -> str:
        current = self._uidvalidity(conn)
        if want and want != "0" and current != "0" and current != want:
            raise ValueError(
                f"message '{msg_id}' is stale (mailbox regenerated: "
                f"UIDVALIDITY {want} -> {current}). Re-run check/search."
            )
        return current

    def _existing(self, conn, uids: list[str]) -> set[str]:
        """Which of these UIDs exist in the selected folder. Servers answer OK
        to STORE/MOVE on a missing UID, so we ask first and report honestly."""
        if not uids:
            return set()
        typ, data = conn.uid("SEARCH", None, "UID", ",".join(uids))
        if typ != "OK":
            return set()
        found = set(_txt(data[0] if data else b"").split())
        return {u for u in uids if u in found}

    def _live(self, conn, items, current):
        """Items safe to change: a full ID whose UIDVALIDITY still matches and
        whose UID still exists. Bare UIDs are refused for changes: without the
        validity we cannot prove it is still the same message."""
        fresh = [(i, v, u) for i, v, u in items
                 if v and v != "0" and current != "0" and v == current]
        there = self._existing(conn, [u for _, _, u in fresh])
        return [(i, v, u) for i, v, u in fresh if u in there]

    @staticmethod
    def _group(msg_ids: list[str]) -> dict[str, list[tuple[str, str | None, str]]]:
        groups: dict[str, list] = {}
        for mid in msg_ids:
            folder, v, u = parse_id(mid)
            groups.setdefault(folder, []).append((mid, v, u))
        return groups

    # -- folders --

    def _list_folders(self, conn) -> list[dict]:
        if self._folders is None:
            typ, data = conn.list()
            if typ != "OK":
                raise ValueError(f"cannot list folders: {_txt(data)}")
            found = fold.parse_list(data)
            fold.assign_roles(found, self.folder_overrides)
            self._folders = found
        return self._folders

    def _resolve(self, conn, name: str | None) -> str:
        if not name or name.upper() == INBOX:
            return INBOX
        return fold.resolve(name, self._list_folders(conn))

    def list_folders(self) -> list[dict]:
        conn = self._login()
        try:
            return [dict(f) for f in self._list_folders(conn)]
        finally:
            self._done(conn)

    def find_folder(self, role: str) -> str | None:
        for f in self.list_folders():
            if f.get("role") == role:
                return f["name"]
        return None

    def folder_counts(self, folder: str) -> dict:
        conn = self._login()
        try:
            real = self._resolve(conn, folder)
            wire = INBOX if real == INBOX else fold.quote_mailbox(real)
            typ, data = conn.status(wire, "(MESSAGES UNSEEN)")
            if typ != "OK":
                raise ValueError(f"cannot read folder '{real}': {_txt(data)}")
            text = _txt(data[0] if data else "")
            msgs = re.search(r"MESSAGES\s+(\d+)", text)
            unseen = re.search(r"UNSEEN\s+(\d+)", text)
            return {"folder": real,
                    "messages": int(msgs.group(1)) if msgs else None,
                    "unread": int(unseen.group(1)) if unseen else None}
        finally:
            self._done(conn)

    def create_folder(self, name: str) -> str:
        conn = self._login()
        try:
            typ, data = conn.create(fold.quote_mailbox(name))
            if typ != "OK":
                raise ValueError(f"cannot create folder '{name}': {_txt(data)}")
            conn.subscribe(fold.quote_mailbox(name))
            self._folders = None
            return name
        finally:
            self._done(conn)

    # -- reading --

    def _search_uids(self, conn, flt: MailFilter | None, limit: int) -> list[str]:
        if flt:
            crit, literal = flt.imap_search()
        else:
            crit, literal = ["ALL"], None
        if literal is not None:
            conn.literal = literal  # imaplib appends it after the last token
            args = crit
        else:
            args = [None, *crit]
        typ, data = conn.uid("SEARCH", *args)
        if typ != "OK":
            raise ValueError(f"search failed: {_txt(data)}")
        found = data[0].split() if data and data[0] else []
        found = sorted(found, key=lambda u: int(u))
        limit = max(1, int(limit or 1))
        return [u.decode() for u in found[-limit:]][::-1]  # newest first

    def _fetch_many(self, conn, folder: str, uids: list[str],
                    headers_only: bool = False) -> dict[str, Message]:
        out: dict[str, Message] = {}
        if not uids:
            return out
        validity = self._uidvalidity(conn)
        # BODY.PEEK never sets \Seen; [HEADER] skips text + attachments entirely
        spec = "(UID FLAGS BODY.PEEK[HEADER])" if headers_only else "(UID FLAGS BODY.PEEK[])"
        for i in range(0, len(uids), FETCH_CHUNK):
            chunk = uids[i:i + FETCH_CHUNK]
            typ, data = conn.uid("FETCH", ",".join(chunk), spec)
            if typ != "OK":
                raise ValueError(f"fetch failed: {_txt(data)}")
            for uid, flags, raw in _parse_fetch(data):
                out[uid] = _to_message(make_id(folder, validity, uid), raw, flags, folder)
        return out

    def _flags_map(self, conn, uids: list[str]) -> dict[str, bytes]:
        """One round trip for FLAGS across many UIDs. Never touches bodies."""
        if not uids:
            return {}
        typ, data = conn.uid("FETCH", ",".join(uids), "(FLAGS)")
        out: dict[str, bytes] = {}
        if typ != "OK" or not data:
            return out
        for item in data:
            raw = item[0] if isinstance(item, tuple) else item
            if not isinstance(raw, bytes):
                continue
            text = raw.decode(errors="replace")
            m = re.search(r"UID\s+(\d+)", text)
            f = re.search(r"FLAGS\s*\(([^)]*)\)", text)
            if m:
                out[m.group(1)] = f.group(1).encode() if f else b""
        return out

    def _cacheable(self, m: Message) -> dict:
        d = m.to_dict()
        if self.cache_mode == "headers":
            d["body"] = ""
            d["snippet"] = ""
            d["_headers_only"] = True
        return d

    def _shape(self, m: Message) -> Message:
        """In headers mode, list views never carry message text."""
        if self.cache_mode == "headers":
            m.body = ""
            m.snippet = ""
        return m

    def list_messages(self, limit: int = 20, folder: str | None = None,
                      flt: MailFilter | None = None) -> list[Message]:
        from . import imap_cache

        conn = self._login()
        try:
            real = self._resolve(conn, folder)
            self._select(conn, real, readonly=True)
            uids = self._search_uids(conn, flt, limit)
            validity = self._uidvalidity(conn)
            cached: dict[str, dict] = {}
            if self.use_cache:
                cached = imap_cache.get_many(self.host, self.username, real, validity, uids)
            missing = [u for u in uids if u not in cached]
            # headers mode: list views carry no text, so never download it
            fresh = self._fetch_many(conn, real, missing,
                                     headers_only=self.cache_mode == "headers")
            if fresh and self.use_cache:
                imap_cache.put_many(self.host, self.username, real, validity,
                                    {u: self._cacheable(m) for u, m in fresh.items()})
            # one cheap FLAGS round trip keeps read-state current for cached rows
            flags = self._flags_map(conn, [u for u in uids if u in cached])
            out = []
            for u in uids:
                if u in fresh:
                    m = fresh[u]
                elif u in cached:
                    m = Message.from_dict(cached[u])
                    if u in flags:
                        m.unread = b"\\Seen" not in flags[u]
                        m.flagged = b"\\Flagged" in flags[u]
                else:
                    continue
                m.folder = real
                out.append(self._shape(m))
            return out
        finally:
            self._done(conn)

    def get_message(self, msg_id: str) -> Message:
        from . import imap_cache

        folder, want, uid = parse_id(msg_id)
        if self.use_cache and want and want != "0":
            hit = imap_cache.get_many(
                self.host, self.username, folder, want, [uid]
            ).get(uid)
            if hit and not hit.get("_headers_only"):
                m = Message.from_dict(hit)
                m.folder = folder
                return m
        conn = self._login()
        try:
            self._select(conn, folder, readonly=True)
            current = self._check_validity(conn, msg_id, want)
            got = self._fetch_many(conn, folder, [uid])
            if uid not in got:
                raise ValueError(f"message '{msg_id}' not found")
            m = got[uid]
            if self.use_cache:
                imap_cache.put_many(self.host, self.username, folder, current,
                                    {uid: self._cacheable(m)})
            return m
        finally:
            self._done(conn)

    def get_attachments(self, msg_id: str) -> list[tuple[str, bytes]]:
        folder, want, uid = parse_id(msg_id)
        conn = self._login()
        try:
            self._select(conn, folder, readonly=True)
            self._check_validity(conn, msg_id, want)
            typ, data = conn.uid("FETCH", uid, "(UID BODY.PEEK[])")
            if typ != "OK":
                raise ValueError(f"message '{msg_id}' not found")
            recs = _parse_fetch(data)
            if not recs:
                raise ValueError(f"message '{msg_id}' not found")
            parsed = BytesParser(policy=policy.default).parsebytes(recs[0][2])
            out: list[tuple[str, bytes]] = []
            if parsed.is_multipart():
                for part in parsed.walk():
                    if part.get_content_disposition() == "attachment":
                        payload = part.get_payload(decode=True) or b""
                        out.append((str(part.get_filename() or "unnamed"), payload))
            return out
        finally:
            self._done(conn)

    # -- changing the mailbox --

    def _store(self, ids: list[str], op: str, flag: str) -> dict[str, bool]:
        out: dict[str, bool] = {}
        conn = self._login()
        try:
            for folder, items in self._group(ids).items():
                self._select(conn, folder, readonly=False)
                current = self._uidvalidity(conn)
                live = self._live(conn, items, current)
                for i, v, u in items:
                    out.setdefault(i, False)  # stale or gone: never touched
                if not live:
                    continue
                typ, _ = conn.uid("STORE", ",".join(u for _, _, u in live), op, f"({flag})")
                ok = typ == "OK"
                for i, _, _ in live:
                    out[i] = ok
                if ok and self.use_cache:
                    self._patch_cache(folder, current, [u for _, _, u in live], flag,
                                      op == "+FLAGS")
            return {i: out.get(i, False) for i in ids}
        finally:
            self._done(conn)

    def _patch_cache(self, folder: str, validity: str, bare_uids: list[str],
                     flag: str, add: bool) -> None:
        from . import imap_cache

        cached = imap_cache.get_many(self.host, self.username, folder, validity, bare_uids)
        patched = {}
        for u, d in cached.items():
            if flag == "\\Seen":
                d["unread"] = add is False  # +FLAGS \Seen => read
            elif flag == "\\Flagged":
                d["flagged"] = add
            patched[u] = d
        if patched:
            imap_cache.put_many(self.host, self.username, folder, validity, patched)

    def mark_seen(self, uids: list[str], seen: bool) -> dict[str, bool]:
        return self._store(uids, "+FLAGS" if seen else "-FLAGS", "\\Seen")

    def mark_flagged(self, uids: list[str], flagged: bool) -> dict[str, bool]:
        return self._store(uids, "+FLAGS" if flagged else "-FLAGS", "\\Flagged")

    def move(self, msg_ids: list[str], dest: str) -> dict[str, bool]:
        from . import imap_cache

        out: dict[str, bool] = {}
        conn = self._login()
        try:
            caps = self._caps(conn)
            target = self._resolve(conn, dest)
            wire_dest = INBOX if target == INBOX else fold.quote_mailbox(target)
            self.warnings = []
            for folder, items in self._group(msg_ids).items():
                same = folder == target
                self._select(conn, folder, readonly=same)  # SELECT to change, EXAMINE to look
                current = self._uidvalidity(conn)
                live = self._live(conn, items, current)
                for i, _, _ in items:
                    out.setdefault(i, False)
                if same:  # already there (if it still exists)
                    for i, _, _ in live:
                        out[i] = True
                    continue
                if not live:
                    continue
                uidset = ",".join(u for _, _, u in live)
                if "MOVE" in caps:
                    typ, _ = conn.uid("MOVE", uidset, wire_dest)
                elif "UIDPLUS" in caps:
                    typ, _ = conn.uid("COPY", uidset, wire_dest)
                    if typ == "OK":
                        typ, _ = conn.uid("STORE", uidset, "+FLAGS.SILENT", "(\\Deleted)")
                        if typ != "OK":
                            self.warnings.append(
                                f"Copied {uidset} to {target} but could not remove it from "
                                f"{folder}: the message is now in both folders.")
                        else:
                            typ, _ = conn.uid("EXPUNGE", uidset)
                            if typ != "OK":  # undo the mark so nothing vanishes later
                                conn.uid("STORE", uidset, "-FLAGS.SILENT", "(\\Deleted)")
                                self.warnings.append(
                                    f"Copied {uidset} to {target} but could not remove it "
                                    f"from {folder}: the message is now in both folders.")
                else:
                    raise RuntimeError(
                        "This server supports neither MOVE nor UIDPLUS. Wipplank will not "
                        "use a plain EXPUNGE, because it can remove other deleted mail."
                    )
                ok = typ == "OK"
                for i, _, _ in live:
                    out[i] = ok
                if ok and self.use_cache:
                    imap_cache.delete_many(self.host, self.username, folder, current,
                                           [u for _, _, u in live])
            return {i: out.get(i, False) for i in msg_ids}
        finally:
            self._done(conn)

    def _append(self, conn, role: str, msg, flags: str) -> str | None:
        """APPEND to the folder with this role. Returns the new message ID if
        the server says (APPENDUID), else None."""
        folder = self._resolve(conn, role)
        typ, data = conn.append(fold.quote_mailbox(folder), flags, time.time(),
                                msg.as_bytes())
        if typ != "OK":
            raise ValueError(f"could not save to {folder}: {_txt(data)}")
        m = re.search(r"APPENDUID\s+(\d+)\s+(\d+)", _txt(data))
        return make_id(folder, m.group(1), m.group(2)) if m else None

    def save_draft(self, to, subject, body, attachments=None, in_reply_to=None,
                   references=None) -> Message:
        msg, names = build_mime(self.from_addr, to, subject, body, attachments,
                                in_reply_to, references, self.from_name)
        self.warnings = []
        conn = self._login()
        try:
            new_id = self._append(conn, "drafts", msg, "(\\Draft \\Seen)")
            folder = self._resolve(conn, "drafts")
        finally:
            self._done(conn)
        return Message(
            id=new_id or f"draft-{uuid.uuid4().hex[:8]}",
            from_=str(msg["From"]), to=to, subject=subject,
            snippet=body[:120], body=body, date=str(msg["Date"]), unread=False,
            labels=["draft"], attachments=names, message_id=str(msg["Message-ID"]),
            in_reply_to=in_reply_to or "", references=list(references or []),
            folder=folder,
        )

    def send(
        self,
        to: str,
        subject: str,
        body: str,
        attachments: list[str] | None = None,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
    ) -> Message:
        msg, names = build_mime(self.from_addr, to, subject, body, attachments,
                                in_reply_to, references, self.from_name)
        self.warnings = []
        ctx = tls_context()
        if self.smtp_port == 465:
            server = smtplib.SMTP_SSL(self.smtp_host, self.smtp_port, context=ctx,
                                      timeout=TIMEOUT)
        else:
            server = smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=TIMEOUT)
        with server as s:
            if self.smtp_port != 465:
                s.starttls(context=ctx)  # refuses to go on in plain text
            s.login(self.username, self.password)
            s.send_message(msg)
        if self.save_sent:
            try:
                conn = self._login()
                try:
                    self._append(conn, "sent", msg, "(\\Seen)")
                finally:
                    self._done(conn)
            except Exception as e:  # sent already; never fail the send for this
                self.warnings.append(f"Sent, but no copy saved in the Sent folder: {e}")
        return Message(
            id=f"smtp-{uuid.uuid4().hex[:8]}",
            from_=str(msg["From"]),
            to=to,
            subject=subject,
            snippet=body[:120],
            body=body,
            date=str(msg["Date"]),
            unread=False,
            labels=["sent"],
            attachments=names,
            message_id=str(msg["Message-ID"]),
            in_reply_to=in_reply_to or "",
            references=list(references or []),
        )
