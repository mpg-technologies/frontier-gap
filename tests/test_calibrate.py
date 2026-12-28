import yaml

from fg import calibrate


def test_cases_exist_and_name_real_faults(tmp_path):
    cases = yaml.safe_load((calibrate.CASES / "cases.yaml").read_text())
    for name, case in {**cases["evidence"], "mutation": cases["mutation"]}.items():
        app = calibrate.build(case, tmp_path / name)
        assert {p.name for p in (app / "tests").iterdir()} >= set(case["tests"])
    assert "passthrough" in (tmp_path / "middleware/refapp/main.py").read_text()


def test_problems_are_reported():
    ok = {"outcomes": {**dict.fromkeys(calibrate.faults(), "caught"), "overlap": "unexercised"}}
    assert len(ok["outcomes"]) == 16 and calibrate.evidence_problem(ok, {"overlap": "unexercised"}) is None
    assert "overlap is unexercised, expected caught" in calibrate.evidence_problem(ok, {})
    assert "capacity not reported" in calibrate.evidence_problem({"outcomes": {}}, {})
    assert "cancel not reported" in calibrate.evidence_problem({"outcomes": {"capacity": "caught"}}, {})
    assert "extra is not a known fault" in calibrate.evidence_problem(
        {"outcomes": {**dict.fromkeys(calibrate.faults(), "caught"), "extra": "caught"}}, {})
    one = {"score": 50.0, "reason": None, "survivors": [{"where": "m:f", "line": 1, "kind": "compare"}]}
    assert calibrate.mutation_problem([one, one]) is None
    assert "differs" in calibrate.mutation_problem([one, {**one, "survivors": []}])
    assert "not measured" in calibrate.mutation_problem([{"score": None, "reason": "no tests found"}])


def test_calibrate_works_before_any_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(calibrate, "ROOT", tmp_path)  # a fresh clone: no runs/ folder
    monkeypatch.setattr(calibrate, "_run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("image is broken")))
    assert calibrate.calibrate() == 1 and "image is broken" in capsys.readouterr().out


def test_a_failed_check_fails_the_command(monkeypatch, capsys):
    monkeypatch.setattr(calibrate, "_run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("image is broken")))
    monkeypatch.setattr(calibrate, "ROOT", calibrate.ROOT)
    assert calibrate.calibrate() == 1
    assert "image is broken" in capsys.readouterr().out
