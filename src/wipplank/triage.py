"""Triage: sort new mail into buckets with simple rules.

Rules file (JSON), one per account:  ~/.config/wipplank/triage/<account>.json

{
  "folders": ["inbox", "junk"],
  "default_category": "review",
  "rules": [
    {"name": "Cloud alarms", "category": "act",
     "from": ["@sns.amazonaws.com", "alerts@"], "subject": "ALARM"},
    {"name": "Receipts", "category": "info", "subject": "re:receipt|invoice",
     "then": ["read"]},
    {"name": "Newsletters", "category": "ignore", "from": "newsletter@",
     "then": ["read", "archive"]}
  ]
}

Matching: every field a rule names must match (AND). A field value is a
string or a list of strings (any one may match). Plain text is a
case-insensitive "contains"; a "re:" prefix makes it a regular expression.
Fields: from, to, cc, subject, folder (role or name). First rule wins.

`then` actions run only with `wipplank triage --apply`, and only when the
account allows "organize": read, unread, flag, archive, move:<folder>.
There is no delete and no send action, on purpose, and no move to Trash or
Junk (those delete or hide mail).
"""
import json
import re
from pathlib import Path

from . import config as cfgmod

CATEGORY_ORDER = ["act", "review", "info", "ignore"]
MATCH_LIMIT = 512
RULE_FIELDS = {"from", "to", "cc", "subject", "folder"}
RULE_KEYS = RULE_FIELDS | {"name", "category", "then"}
FILE_KEYS = {"folders", "default_category", "rules"}
_SIMPLE_ACTIONS = {"read", "unread", "flag", "archive"}

EXAMPLE = {
    "folders": ["inbox", "junk"],
    "default_category": "review",
    "rules": [
        {"name": "Cloud and uptime alarms", "category": "act",
         "subject": ["re:\\bALARM\\b", "is down", "outage", "incident"]},
        {"name": "Payment problems", "category": "act",
         "subject": ["payment failed", "card declined", "past due", "action required"]},
        {"name": "Security notices", "category": "act",
         "subject": ["security alert", "new sign-in", "password changed", "suspicious"]},
        {"name": "Expiring things", "category": "act",
         "subject": ["expires", "expiring", "renewal", "will be suspended"]},
        {"name": "Receipts and invoices", "category": "info",
         "subject": ["receipt", "invoice", "payment received", "payout"]},
        {"name": "Builds and deploys", "category": "info",
         "subject": ["build", "deploy", "pipeline", "review status"]},
        {"name": "Newsletters", "category": "ignore",
         "from": ["newsletter@", "news@", "marketing@", "no-reply@mailchimp"]},
    ],
}


class RulesError(ValueError):
    pass


def rules_path(account: str | None) -> Path:
    return cfgmod.CONFIG_DIR / "triage" / f"{account or 'default'}.json"


def write_example(path: Path, force: bool = False) -> bool:
    from .util import write_private

    if path.exists() and not force:
        return False
    write_private(path, json.dumps(EXAMPLE, indent=2) + "\n")
    return True


def _as_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return v
    raise RulesError(f"expected text or a list of text, got {v!r}")


def _compile(pattern: str):
    if pattern.startswith("re:"):
        return re.compile(pattern[3:], re.IGNORECASE)
    return re.compile(re.escape(pattern), re.IGNORECASE)


def validate_action(action: str) -> str:
    if action in _SIMPLE_ACTIONS:
        return action
    if action.startswith("move:") and len(action) > 5:
        if action[5:].strip().lower() in ("trash", "junk", "spam", "bin", "deleted items"):
            raise RulesError(f"'{action}': rules may not move mail to Trash or Junk")
        return action
    raise RulesError(
        f"unknown action '{action}'. Use read, unread, flag, archive or move:<folder>."
    )


def load_rules(path: Path) -> dict:
    if not path.exists():
        raise RulesError(
            f"no rules file at {path}. Run `wipplank triage --init` to write an example."
        )
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise RulesError(f"{path} is not valid JSON: {e}") from None
    return parse_rules(data, str(path))


def parse_rules(data: dict, where: str = "rules") -> dict:
    if not isinstance(data, dict):
        raise RulesError(f"{where}: top level must be an object")
    extra = set(data) - FILE_KEYS
    if extra:
        raise RulesError(f"{where}: unknown keys {sorted(extra)}")
    if not isinstance(data.get("rules") or [], list):
        raise RulesError(f"{where}: 'rules' must be a list")
    try:
        _as_list(data.get("folders"))
    except RulesError as e:
        raise RulesError(f"{where}: folders: {e}") from None
    rules = []
    for i, raw in enumerate(data.get("rules") or []):
        name = raw.get("name") or f"rule {i + 1}" if isinstance(raw, dict) else f"rule {i + 1}"
        if not isinstance(raw, dict):
            raise RulesError(f"{where}: {name} must be an object")
        extra = set(raw) - RULE_KEYS
        if extra:
            raise RulesError(f"{where}: {name} has unknown keys {sorted(extra)}")
        if not raw.get("category"):
            raise RulesError(f"{where}: {name} needs a category")
        if not (set(raw) & RULE_FIELDS):
            raise RulesError(f"{where}: {name} matches nothing (give from/to/cc/subject/folder)")
        compiled = {}
        for field in RULE_FIELDS - {"folder"}:
            try:
                pats = [_compile(p) for p in _as_list(raw.get(field))]
            except (RulesError, re.error) as e:
                raise RulesError(f"{where}: {name}, field '{field}': {e}") from None
            if pats:
                compiled[field] = pats
        try:
            then = [validate_action(a) for a in _as_list(raw.get("then"))]
            folders = [f.lower() for f in _as_list(raw.get("folder"))]
        except RulesError as e:
            raise RulesError(f"{where}: {name}: {e}") from None
        # a move changes the message ID, so marks run first and moves last
        then = sorted(then, key=lambda a: a == "archive" or a.startswith("move:"))
        if sum(1 for a in then if a == "archive" or a.startswith("move:")) > 1:
            raise RulesError(f"{where}: {name}: only one archive/move action per rule")
        rules.append({"name": name, "category": str(raw["category"]),
                      "match": compiled, "folder": folders, "then": then})
    return {
        "folders": _as_list(data.get("folders")) or ["inbox", "junk"],
        "default_category": str(data.get("default_category") or "review"),
        "rules": rules,
    }


def _hit(rule: dict, m, folder_name: str, folder_role: str | None) -> bool:
    if rule["folder"]:
        names = {folder_name.lower(), (folder_role or "").lower()}
        if not names & set(rule["folder"]):
            return False
    # strangers write these headers: cap the length so no pattern runs for long
    values = {"from": m.from_, "to": m.to, "cc": getattr(m, "cc", ""),
              "subject": m.subject}
    for field, pats in rule["match"].items():
        text = (values.get(field) or "")[:MATCH_LIMIT]
        if not any(p.search(text) for p in pats):
            return False
    return True


def classify(m, rules: dict, folder_name: str, folder_role: str | None) -> dict:
    for rule in rules["rules"]:
        if _hit(rule, m, folder_name, folder_role):
            return {"category": rule["category"], "rule": rule["name"],
                    "then": list(rule["then"])}
    return {"category": rules["default_category"], "rule": None, "then": []}


def order_key(category: str) -> tuple[int, str]:
    try:
        return (CATEGORY_ORDER.index(category), category)
    except ValueError:
        return (len(CATEGORY_ORDER), category)


def run(be, rules: dict, flt, limit: int = 100) -> dict:
    """Scan the rule folders, classify, return a report (no changes)."""
    folders = {f["name"]: f.get("role") for f in _safe_folders(be)}
    scanned, skipped, items = [], [], []
    for wanted in rules["folders"]:
        try:
            msgs = be.list_messages(limit, folder=wanted, flt=flt)
        except ValueError as e:
            skipped.append({"folder": wanted, "reason": str(e)})
            continue
        real = msgs[0].folder if msgs and msgs[0].folder else wanted
        role = folders.get(real) or (wanted.lower() if wanted.lower() in
                                     ("inbox", "junk", "archive", "sent", "drafts", "trash")
                                     else None)
        scanned.append({"folder": real, "asked": wanted, "count": len(msgs)})
        for m in msgs:
            c = classify(m, rules, real, role)
            items.append({**m.to_dict(), **c, "folder": real})
    items.sort(key=lambda d: order_key(d["category"]))
    counts: dict[str, int] = {}
    for d in items:
        counts[d["category"]] = counts.get(d["category"], 0) + 1
    return {"scanned": scanned, "skipped": skipped, "counts": counts, "items": items}


def _safe_folders(be) -> list[dict]:
    try:
        return be.list_folders()
    except NotImplementedError:
        return []


def apply(be, items: list[dict], person: bool = False) -> list[dict]:
    """Run the items' `then` actions, batched: one call per action kind (and
    per move target), marks before moves. Returns one row per id + action."""
    from . import policy

    marks: dict[str, list[str]] = {}
    moves: dict[str, list[str]] = {}
    for it in items:
        for action in it.get("then") or []:
            if action == "archive" or action.startswith("move:"):
                moves.setdefault(action, []).append(it["id"])
            else:
                marks.setdefault(action, []).append(it["id"])
    done: list[dict] = []

    def record(action, ids, fn):
        try:
            res = fn(ids)
            done.extend({"id": i, "action": action, "ok": bool(res.get(i))} for i in ids)
        except Exception as e:  # keep going; report every failure
            done.extend({"id": i, "action": action, "ok": False, "error": str(e)}
                        for i in ids)

    calls = {"read": lambda ids: be.mark_seen(ids, True),
             "unread": lambda ids: be.mark_seen(ids, False),
             "flag": lambda ids: be.mark_flagged(ids, True)}
    for action, ids in marks.items():
        record(action, ids, calls[action])
    for action, ids in moves.items():
        dest = "archive" if action == "archive" else action[5:]
        role = None
        try:
            role = be.folder_role(dest) if action != "archive" else "archive"
        except NotImplementedError:
            pass
        if role in policy.PERSON_ONLY_ROLES and not person:
            done.extend({"id": i, "action": action, "ok": False,
                         "error": f"{dest} is a {role} folder: only a person may move mail there"}
                        for i in ids)
            continue
        record(action, ids, (lambda d: (lambda ids: be.move(ids, d)))(dest))
    return done
