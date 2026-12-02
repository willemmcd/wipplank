"""Agent access levels.

Every account has an `agent_access` level. It limits what a caller that
is NOT a person at a terminal (an agent, a script, the MCP server) may do:

  read      look only: list, read, search, folders, triage report
  organize  read + changes that stay inside your mailbox: mark, move,
            archive, save drafts to the Drafts folder
  send      organize + mail that leaves: send, reply, forward

A person at an interactive terminal may always act; for a send above the
account level they must confirm first. Accounts without the key keep the
old behaviour ("send") so existing setups do not break; `auth login`
writes "organize" for new accounts.
"""
import sys

LEVELS = ("read", "organize", "send")
_RANK = {name: i for i, name in enumerate(LEVELS)}
DEFAULT_NEW_ACCOUNT = "organize"
LEGACY_DEFAULT = "send"


class AccessDenied(Exception):
    """A non-interactive caller asked for more than the account allows."""


def rank(level: str) -> int:
    return _RANK.get(level, 0)  # unknown -> most restrictive


def allows(have: str, need: str) -> bool:
    return rank(have) >= rank(need)


def lowest(*levels: str) -> str:
    return min(levels, key=rank)


def validate(level: str) -> str:
    if level not in _RANK:
        raise ValueError(f"unknown access level '{level}'. Choose {', '.join(LEVELS)}.")
    return level


def account_level(account: str | None) -> str:
    """The configured level for a named account (demo/unnamed: send)."""
    if not account:
        return LEGACY_DEFAULT
    from . import config as cfgmod

    acct = cfgmod.get_account(account) or {}
    level = acct.get("agent_access", LEGACY_DEFAULT)
    return level if level in _RANK else "read"


def backend_level(be) -> str:
    if getattr(be, "name", "") == "demo":
        return "send"
    return account_level(getattr(be, "account", None))


def is_interactive() -> bool:
    """A person at a terminal: both stdin and stdout are TTYs."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def person_confirms(question: str, expected: str) -> bool:
    """A person must type `expected` back. Used for raising trust: an agent
    driving a fake terminal would have to answer on purpose."""
    if not is_interactive():
        return False
    try:
        answer = input(f"{question}\nType '{expected}' to confirm: ")
    except EOFError:
        return False
    return answer.strip() == expected


# Destinations that delete or hide mail. Agents may never move mail there,
# whatever their level: Trash and Junk are emptied by most servers.
PERSON_ONLY_ROLES = ("trash", "junk")


def denied_message(account: str | None, have: str, need: str, action: str) -> str:
    who = f"account '{account}'" if account else "this account"
    hint = ""
    if need == "send" and allows(have, "organize"):
        hint = " Use --to-drafts to put it in your Drafts folder instead."
    return (f"Blocked: {action} needs agent access '{need}', but {who} allows "
            f"'{have}'.{hint} A person can run it in a terminal.")
