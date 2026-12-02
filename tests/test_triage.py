"""Triage rules on the demo backend (it has INBOX + Junk)."""
import json

import pytest

from wipplank import triage as tri
from wipplank.cli import app

RULES = {
    "folders": ["inbox", "junk"],
    "rules": [
        {"name": "Alarms", "category": "act", "subject": "re:\\bALARM\\b",
         "then": ["move:inbox", "flag"]},
        {"name": "Boss", "category": "info", "from": "@boring.inc", "then": ["read"]},
        {"name": "Fun", "category": "ignore", "from": ["@mars.dev", "@nowhere"]},
    ],
}


def _write(tmp_path, data=RULES):
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(data))
    return p


def test_classify_order_and_folders(demo_backend, tmp_path):
    rules = tri.load_rules(_write(tmp_path))
    report = tri.run(demo_backend, rules, flt=None, limit=50)
    cats = [(i["id"], i["category"], i["rule"]) for i in report["items"]]
    assert cats[0] == ("demo-4", "act", "Alarms")          # act first, found in Junk
    assert ("demo-1", "review", None) in cats               # no rule -> review
    assert ("demo-2", "info", "Boss") in cats
    assert ("demo-3", "ignore", "Fun") in cats
    assert report["counts"] == {"act": 1, "review": 1, "info": 1, "ignore": 1}
    assert {s["folder"] for s in report["scanned"]} == {"INBOX", "Junk"}


def test_actions_run_moves_last(demo_backend, tmp_path):
    rules = tri.load_rules(_write(tmp_path))
    assert rules["rules"][0]["then"] == ["flag", "move:inbox"]  # move sorted last
    report = tri.run(demo_backend, rules, flt=None, limit=50)
    done = tri.apply(demo_backend, [i for i in report["items"] if i["then"]])
    assert all(d["ok"] for d in done), done
    m4 = demo_backend.get_message("demo-4")
    assert m4.folder == "INBOX" and m4.flagged
    assert demo_backend.get_message("demo-2").unread is False


@pytest.mark.parametrize("bad,msg", [
    ({"rules": [{"category": "act"}]}, "matches nothing"),
    ({"rules": [{"subject": "x"}]}, "needs a category"),
    ({"rules": [{"category": "a", "subject": "re:("}]}, "subject"),
    ({"rules": [{"category": "a", "subject": "x", "then": ["delete"]}]}, "unknown action"),
    ({"rules": [{"category": "a", "subject": "x", "then": ["send"]}]}, "unknown action"),
    ({"rules": [{"category": "a", "subjekt": "x"}]}, "unknown keys"),
    ({"rulez": []}, "unknown keys"),
])
def test_rules_validation(bad, msg):
    with pytest.raises(tri.RulesError, match=msg):
        tri.parse_rules(bad)


def test_cli_triage_init_and_run(cli_runner, tmp_path):
    p = tmp_path / "r.json"
    r = cli_runner.invoke(app, ["--backend", "demo", "triage", "--init", "--rules", str(p)])
    assert r.exit_code == 0 and p.exists()
    tri.load_rules(p)  # the example is valid
    r = cli_runner.invoke(app, ["--backend", "demo", "triage", "--rules", str(_write(tmp_path)),
                                "--since", "any", "--json"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert out["items"][0]["category"] == "act"
    assert all(i["unread"] for i in out["items"])  # default: unread only
    r = cli_runner.invoke(app, ["--backend", "demo", "--no-fun", "triage", "--rules",
                                str(_write(tmp_path)), "--since", "any"])
    assert r.exit_code == 0 and "ACT (1)" in r.output and "[Junk]" in r.output


def test_cli_triage_apply_respects_policy(cli_runner, tmp_path, monkeypatch, demo_backend):
    import wipplank.cli as climod
    from wipplank import config as cfgmod

    cfgmod.save_account("biz", {"type": "imap", "username": "u", "agent_access": "read"})
    demo_backend.name = "imap"  # pretend: policy only skips demo
    demo_backend.account = "biz"
    monkeypatch.setattr(climod, "get_backend", lambda *a, **k: demo_backend)
    r = cli_runner.invoke(app, ["triage", "--rules", str(_write(tmp_path)),
                                "--since", "any", "--apply"])
    assert r.exit_code == 3 and "organize" in r.output
    assert demo_backend.get_message("demo-4").folder == "Junk"  # untouched


def test_folders_move_archive_cli(cli_runner):
    r = cli_runner.invoke(app, ["--backend", "demo", "folders", "--counts", "--json"])
    assert r.exit_code == 0, r.output
    junk = [f for f in json.loads(r.output) if f["role"] == "junk"][0]
    assert junk["messages"] == 1 and junk["unread"] == 1
    r = cli_runner.invoke(app, ["--backend", "demo", "check", "--folder", "junk", "--json"])
    assert [m["id"] for m in json.loads(r.output)] == ["demo-4"]
    r = cli_runner.invoke(app, ["--backend", "demo", "check", "--unread", "--from",
                                "boring", "--json"])
    assert [m["id"] for m in json.loads(r.output)] == ["demo-2"]
    r = cli_runner.invoke(app, ["--backend", "demo", "search", "--subject", "rocket", "--json"])
    assert [m["id"] for m in json.loads(r.output)] == ["demo-3"]
    r = cli_runner.invoke(app, ["--backend", "demo", "search"])
    assert r.exit_code != 0  # nothing to search for
    r = cli_runner.invoke(app, ["--backend", "demo", "move", "demo-1", "--to", "archive",
                                "--json"])
    assert r.exit_code == 0 and json.loads(r.output)["moved"] == {"demo-1": True}
    r = cli_runner.invoke(app, ["--backend", "demo", "archive", "nope"])
    assert r.exit_code == 1
