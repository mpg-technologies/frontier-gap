import importlib
import sys
from datetime import date, datetime

import pytest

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
    monkeypatch.setattr("fg.runner.run_hidden_tests", lambda app, crs, tests, previous=None: {"ok": True})
    assert cli.main(["test", str(tmp_path), "--tests", str(tmp_path)]) == 0


def test_score_and_report_need_no_private_kit():
    assert {"score", "report", "quality", "mutation", "doctor", "images"}.isdisjoint(cli.PRIVATE_CMDS)


@pytest.fixture
def refapp(monkeypatch):
    monkeypatch.syspath_prepend(str(fg.PRIVATE / "reference"))
    yield importlib.import_module
    for name in [n for n in sys.modules if n.split(".")[0] == "refapp"]:
        del sys.modules[name]


def test_the_reference_reads_only_the_date_formats_the_contract_names(refapp):
    timeutil = refapp("refapp.timeutil")
    assert timeutil.parse_local("2027-02-01T09:00") == datetime(2027, 2, 1, 9)
    assert timeutil.parse_date("2027-02-01") == date(2027, 2, 1)
    for text in ("2027-2-1T9:00", "2027-02-01T9:00", "2027-02-01 09:00", "2027-02-01T09:00:00", None, 5):
        assert timeutil.parse_local(text) is None, text
    for text in ("20270201", "2027-W05-1", "2027-2-1", "2027-02-30", None, 5):
        assert timeutil.parse_date(text) is None, text


def test_the_reference_refuses_other_forms_of_until_and_week(refapp):
    recurrence = refapp("refapp.recurrence")
    monthly = {"freq": "monthly", "week": 2, "weekday": "TUE", "until": "2027-04-30"}

    def days(**change):
        return recurrence.expand({**monthly, **change}, date(2027, 2, 1), monthly=True)
    assert days() == [date(2027, 2, 9), date(2027, 3, 9), date(2027, 4, 13)]
    for change in ({"week": 2.0}, {"week": True}, {"week": "2"}, {"until": "20270430"}, {"until": "2027-W17-5"}):
        with pytest.raises(recurrence.RepeatError):
            days(**change)
