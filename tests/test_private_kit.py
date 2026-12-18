import fg
from fg import cli


def test_commands_needing_answers_refuse_without_private_kit(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(fg, "has_private", lambda: False)
    for argv in (["validate"], ["test", str(tmp_path)], ["run", "--combo", "x"], ["run-step", str(tmp_path), "build"],
                 ["footprint", str(tmp_path), "a", "b"]):
        assert cli.main(argv) == 2, argv
        assert "Restore kit/private from a complete Frontier Gap checkout" in capsys.readouterr().err


def test_test_command_with_explicit_tests_dir_needs_no_private_kit(monkeypatch, tmp_path):
    monkeypatch.setattr(fg, "has_private", lambda: False)
    monkeypatch.setattr("fg.runner.run_hidden_tests", lambda app, crs, tests: {"ok": True})
    assert cli.main(["test", str(tmp_path), "--tests", str(tmp_path)]) == 0


def test_score_and_report_need_no_private_kit():
    assert {"score", "report", "quality", "mutation", "doctor", "images"}.isdisjoint(cli.PRIVATE_CMDS)
