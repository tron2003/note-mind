"""The backend's command-line surface: --version and --self-test."""

from __future__ import annotations

from backend import main as main_mod
from backend.version import __version__


def test_version_flag(capsys):
    assert main_mod.main(["--version"]) == 0
    assert __version__ in capsys.readouterr().out


def test_self_test_passes_in_a_complete_environment(capsys):
    assert main_mod.main(["--self-test"]) == 0
    out = capsys.readouterr().out
    assert "PASS" in out
    assert "sqlite fts5" in out and "FAIL" not in out


def test_self_test_reports_a_missing_dependency(monkeypatch, capsys):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "send2trash":
            raise ImportError("simulated missing hidden import")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert main_mod.self_test() == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "trash" in out
