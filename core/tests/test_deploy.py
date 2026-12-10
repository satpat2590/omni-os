"""``omni deploy`` is the web/dist rebuild, and a failed build is a failed deploy."""
import sys
import types

from omni_core import cli


def test_deploy_rebuilds_web_and_fails_when_the_build_fails(monkeypatch, capsys):
    calls = {}
    fake = types.ModuleType("web_build")

    def main(argv=None):
        calls["argv"] = list(argv or [])
        print("rebuilt web/dist at abc")
        if calls.get("fail"):
            print("omni: web build failed", file=sys.stderr)
            raise SystemExit(1)

    fake.main = main
    monkeypatch.setitem(sys.modules, "web_build", fake)

    assert cli.main(["deploy", "--force"]) == 0
    assert calls["argv"] == ["--force"]
    assert "rebuilt web/dist" in capsys.readouterr().out

    calls["fail"] = True
    assert cli.main(["deploy", "--root", "/tmp/checkout"]) == 1
    assert "web build failed" in capsys.readouterr().err
    assert calls["argv"] == ["--root", "/tmp/checkout"]
