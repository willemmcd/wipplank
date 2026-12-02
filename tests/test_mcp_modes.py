"""MCP server: tools per mode, per-call account check, untrusted tags."""
import pytest

from wipplank import mcp_server


class FakeMCP:
    def __init__(self, name):
        self.tools = {}

    def tool(self):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco

    def run(self):
        pass


@pytest.fixture()
def server(monkeypatch):
    import types

    holder = {}

    def make(name):
        holder["mcp"] = FakeMCP(name)
        return holder["mcp"]

    monkeypatch.setitem(__import__("sys").modules, "fastmcp",
                        types.SimpleNamespace(FastMCP=make))

    def start(mode="read", backend="demo", account=None):
        mcp_server.run(backend_kind=backend, account=account, mode=mode)
        return holder["mcp"].tools

    return start


READ = {"backend_status", "list_emails", "read_email", "search_emails", "list_folders",
        "list_attachments", "triage"}
ORGANIZE = {"mark_emails", "move_emails", "archive_emails", "draft_email", "draft_reply"}
SEND = {"send_email", "reply_email", "forward_email"}


def test_default_mode_is_read_only(server):
    tools = server()
    assert set(tools) == READ


def test_organize_and_send_modes(server):
    assert set(server("organize")) == READ | ORGANIZE
    assert set(server("send")) == READ | ORGANIZE | SEND


def test_cli_mcp_defaults_to_read(cli_runner, monkeypatch):
    from wipplank.cli import app

    seen = {}
    monkeypatch.setattr(mcp_server, "run", lambda **k: seen.update(k))
    r = cli_runner.invoke(app, ["--backend", "demo", "mcp"])
    assert r.exit_code == 0 and seen["mode"] == "read"
    r = cli_runner.invoke(app, ["--backend", "demo", "mcp", "--mode", "everything"])
    assert r.exit_code != 0


def test_mail_is_tagged_untrusted(server):
    tools = server()
    rows = tools["list_emails"](limit=5)
    assert rows and all(r["untrusted_content"] for r in rows)
    assert tools["read_email"]("demo-1")["untrusted_content"] is True
    assert "untrusted" in tools["read_email"].__doc__


def test_account_level_caps_server_mode(server, monkeypatch, imap_backend):
    from wipplank import config as cfgmod

    cfgmod.save_account("biz", {"type": "imap", "username": "u", "agent_access": "organize"})
    imap_backend.account = "biz"
    monkeypatch.setattr("wipplank.backends.get_backend", lambda *a, **k: imap_backend)
    tools = server("send", account="biz")
    with pytest.raises(PermissionError, match="needs 'send'"):
        tools["send_email"]("x@y", "s", "b")
    # organize still works: a draft, nothing sent
    d = tools["draft_email"]("x@y", "s", "b")
    assert d["folder"] == "INBOX.Drafts"
    status = tools["backend_status"]()
    assert status["effective"] == "organize" and status["server_mode"] == "send"


def test_resolve_reports_account_type():
    from wipplank import config as cfgmod

    cfgmod.save_account("g", {"type": "gmail"})
    cfg = cfgmod.load_config()
    cfg["default_account"] = "g"
    cfgmod.save_config(cfg)
    assert mcp_server._resolve() == ("g", "gmail")


async def test_real_fastmcp_lists_tools_per_mode():
    fastmcp = pytest.importorskip("fastmcp", reason="needs pip install wipplank[mcp]")

    async def names(mode):
        srv = mcp_server.build("demo", None, mode)
        async with fastmcp.Client(srv) as client:
            return {t.name for t in await client.list_tools()}

    assert await names("read") == READ
    assert await names("send") == READ | ORGANIZE | SEND
    srv = mcp_server.build("demo", None, "read")
    async with fastmcp.Client(srv) as client:
        res = await client.call_tool("list_emails", {"limit": 2, "folder": "junk"})
        text = str(res)
        assert "demo-4" in text and "untrusted_content" in text
