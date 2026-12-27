import json
import sys
from dataclasses import replace

import pytest

from evals import benchmark_accuracy as runner
from evals.sql_benchmarks import Case


@pytest.fixture
def case(tmp_path):
    path = tmp_path / "demo.sqlite"
    path.touch()
    return Case(0, "demo", "Question?", "SELECT 1 UNION ALL SELECT 2", "", path)


def test_blind_balanced_sample(case):
    cases = [replace(case, id=i, db_id=db)
             for i, db in enumerate(["b"] * 5 + ["a"] * 5 + ["c"])]
    selected = runner.sample_cases(cases, 2, 42)
    assert selected == runner.sample_cases(cases, 2, 42)
    assert [c.id for c in selected] == [5, 9, 2, 1, 10]
    assert runner.blind_questions([case, replace(case, evidence="hint")]) == [
        {"id": 0, "db_id": "demo", "question": "Question?"},
        {"id": 0, "db_id": "demo", "question": "Question?", "evidence": "hint"},
    ]


@pytest.mark.parametrize("reference,prediction,expected", [
    ("SELECT 1 UNION ALL SELECT 2", "SELECT 2 UNION ALL SELECT 1", "correct"),
    ("SELECT 1 UNION ALL SELECT 1", "SELECT 1", "incorrect"),
    ("SELECT 1, 2", "SELECT 2, 1", "incorrect"),
    ("SELECT 1, NULL", "SELECT 1", "incorrect"),
    ("SELECT 1 UNION SELECT 2 ORDER /*sort*/ BY 1", "SELECT 2 UNION ALL SELECT 1", "incorrect"),
    ("SELECT * FROM (SELECT 1 UNION SELECT 2 ORDER BY 1)", "SELECT 2 UNION ALL SELECT 1", "correct"),
    ("SELECT 'order by' UNION ALL SELECT 2", "SELECT 2 UNION ALL SELECT 'order by'", "correct"),
    ("SELECT 1 WHERE 0", "SELECT 2 WHERE 0", "correct"),
    ("SELECT 1 WHERE 0", "-- no prediction", "prediction_error"),
    ("SELECT 1", "CREATE TABLE t(a)", "prediction_error"),
])
def test_execution(case, reference, prediction, expected):
    result = runner.score_case(replace(case, reference_sql=reference), prediction)
    assert result["status"] == expected


def test_denominator_and_order(case):
    cases = [replace(case, id=i) for i in range(4)]
    cases.append(replace(case, id=4, reference_sql="SELECT bad_column"))
    report = runner.score(cases, {"0": "SELECT 2", "1": case.reference_sql, "3": "bad sql"})
    assert report["total"] == 5
    assert report["scored"] == 4
    assert report["accuracy"] == 0.25
    assert [r["status"] for r in report["results"]] == [
        "incorrect", "correct", "missing", "prediction_error", "reference_error",
    ]
    assert runner.score(cases[-1:], {})["accuracy"] is None


@pytest.mark.parametrize("data", ['{"0":"a","0":"b"}', '{"1":"sql"}', '{"0":42}', '[]'])
def test_invalid_predictions(case, tmp_path, data):
    path = tmp_path / "predictions.json"
    path.write_text(data)
    with pytest.raises(ValueError):
        runner.load_predictions(path, [case])


def test_cli(case, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "prepare", lambda suite, cache: [case])
    path = tmp_path / "predictions.json"
    path.write_text('{"0":"SELECT 2 UNION ALL SELECT 1"}')
    args = ["runner", "spider", "--per-db", "2"]
    monkeypatch.setattr(sys, "argv", args)
    assert runner.main() == 0
    assert json.loads(capsys.readouterr().out) == runner.blind_questions([case])
    monkeypatch.setattr(sys, "argv", args + ["--predictions", str(path)])
    assert runner.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["accuracy"] == 1
    assert report["seed"] == 42
    assert report["suite"] == "spider"
