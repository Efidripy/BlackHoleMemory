"""Regression receipts must be reproducible, content-free and safe to retain."""

import json
from pathlib import Path

import pytest

from blackholememory import retrieval_history as history
from tests.unit.test_memory_eval import _load_eval_module


def _sample(
    monkeypatch, *, wrong=False, timeout=False, bad_refusal=False, empty=False, limit=5
):
    corpus = {
        "schema": "bhm.memory-golden.v1",
        "items": [
            {
                "id": "private-a",
                "q": "private question",
                "expected_ids": ["private-memory"],
                "kind": "private-kind",
                "project": "private-project",
            },
            {"id": "private-b", "q": "private unknown", "expect_none": True},
        ],
    }
    ev = _load_eval_module()

    def request(**kwargs):
        if kwargs["query"] == "private question":
            if empty:
                return (
                    {"memories": [], "answerability": {"status": "none"}},
                    40,
                    4,
                    None,
                )
            if timeout:
                return None, 0, 45, "private transport failure"
            memory = {
                "id": "private-other" if wrong else "private-memory",
                "title": "private title",
            }
            return (
                {"memories": [memory], "answerability": {"status": "weak"}},
                90,
                3.456,
                None,
            )
        first = {"id": "private-miss"} if bad_refusal else None
        return (
            {
                "memories": [first] if first else [],
                "answerability": {"status": "confident" if first else "none"},
            },
            20,
            7.886,
            None,
        )

    monkeypatch.setattr(ev, "make_search_request", request)
    report = ev.run_evaluation(
        corpus,
        base_url="http://127.0.0.1:8000",
        token="unused",
        top=3,
        limit=limit,
        abstain=True,
        detail="compact",
    )
    return corpus, report


def _args(tmp_path, corpus, report, baseline=None):
    args = ["--history-dir", str(tmp_path / "history"), "--revision", "abc1234"]
    for key, payload in (
        ("golden", corpus),
        ("report", report),
        ("baseline", baseline),
    ):
        if payload is None:
            continue
        path = tmp_path / (key + ".json")
        path.write_text(json.dumps(payload), encoding="utf-8")
        args.extend(["--" + key, str(path)])
    return args


def test_offline_gate_tracks_real_ranking_abstention_and_timing(tmp_path, capsys):
    args = ["--offline", "--revision", "0123456", "--history-dir", str(tmp_path)]
    assert history.main(args) == 0
    check = json.loads(capsys.readouterr().out)
    assert check["ok"] and check["mode"] == "offline"
    assert check["metrics"]["precision_at_k"] == check["metrics"]["recall_at_k"] == 1
    assert check["metrics"]["false_answers"] == check["metrics"]["false_confident"] == 0
    assert check["metrics"]["correct_refusal_rate"] == 1
    assert check["metrics"]["latency_ms"]["p95"] >= 0
    assert history.main([*args, "--max-p95-ms", "1e-10"]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["failed_checks"] == ["latency_p95"]
    assert len(list(tmp_path.glob("*.json"))) == 2


def test_ranking_failure_breaks_the_offline_gate(monkeypatch, tmp_path, capsys):
    from blackholememory import app_core_hit

    monkeypatch.setattr(app_core_hit, "_rank_hybrid_vector_hits", lambda *a, **kw: [])
    assert (
        history.main(
            ["--offline", "--revision", "abc1234", "--history-dir", str(tmp_path)]
        )
        == 1
    )
    assert "recall_at_k" in json.loads(capsys.readouterr().out)["failed_checks"]


def test_append_only_history_recomputes_counts_and_never_copies_content(
    monkeypatch, tmp_path, capsys
):
    corpus, report = _sample(monkeypatch)
    args = _args(tmp_path, corpus, report, report)
    for _ in range(2):
        assert history.main(args) == 0
    receipts = list((tmp_path / "history").glob("*.json"))
    assert len(receipts) == 2
    assert "private" not in capsys.readouterr().out
    for path in receipts:
        raw = path.read_text("utf8")
        assert "private" not in raw
        obj = json.loads(raw)
        assert obj["measurement"] == report["measurement"]
        assert obj["metrics"]["recall_at_k"] == 1
        assert obj["metrics"]["precision_at_k"] == 0.333333
        assert obj["reference"] == obj["metrics"]


@pytest.mark.parametrize(
    ("changes", "metric"),
    [
        ({"wrong": True}, "precision_at_k"),
        ({"empty": True}, "false_refusal_rate"),
        ({"timeout": True}, "request_errors"),
        ({"bad_refusal": True}, "false_answer_rate"),
    ],
)
def test_regressions_write_failed_receipts_without_leaking_details(
    monkeypatch, tmp_path, capsys, changes, metric
):
    corpus, baseline = _sample(monkeypatch)
    _, report = _sample(monkeypatch, **changes)
    assert history.main(_args(tmp_path, corpus, report, baseline)) == 1
    output = capsys.readouterr().out
    assert "private" not in output
    receipt = json.loads(output)
    assert not receipt["ok"] and metric in receipt["failed_checks"]


@pytest.mark.parametrize(
    "break_input",
    [
        lambda c, r: c["items"][0].update(q="other"),
        lambda c, r: r["measurement"].update(detail="private detail"),
        lambda c, r: r["measurement"].update(questions=0),
        lambda c, r: r["items"][1].update(id="private-a"),
        lambda c, r: r["items"][0].update(passed=False),
        lambda c, r: r["items"][0]["top_details"][0].update(id="other"),
        lambda c, r: r["summary"].update(false_answer_rate=0.25),
        lambda c, r: r["summary"].update(refusal_policy="legacy_weak_or_empty"),
        lambda c, r: r["items"][0].update(latency_ms=float("nan")),
        lambda c, r: r["summary"]["latency_ms"].update(p95=99999),
    ],
)
def test_inconsistent_reports_fail_closed(monkeypatch, tmp_path, capsys, break_input):
    corpus, report = _sample(monkeypatch)
    break_input(corpus, report)
    assert history.main(_args(tmp_path, corpus, report)) == 2
    assert not (tmp_path / "history").exists()
    assert "private" not in capsys.readouterr().err


def test_incomparable_settings_and_invalid_revision_do_not_write(monkeypatch, tmp_path):
    corpus, report = _sample(monkeypatch)
    _, baseline = _sample(monkeypatch, limit=6)
    assert history.main(_args(tmp_path, corpus, report, baseline)) == 2
    assert (
        history.main([*_args(tmp_path, corpus, report), "--revision", "not-a-sha"]) == 2
    )
    assert not (tmp_path / "history").exists()


def test_linked_history_directory_is_rejected(monkeypatch, tmp_path):
    corpus, report = _sample(monkeypatch)
    target = tmp_path / "other"
    target.mkdir()
    try:
        (tmp_path / "history").symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    assert history.main(_args(tmp_path, corpus, report)) == 2
    assert not list(target.iterdir())


def test_ci_publishes_offline_aggregates_with_existing_pinned_upload():
    workflow = (
        Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
    ).read_text("utf-8")
    assert "python -m blackholememory.retrieval_history --offline" in workflow
    assert ' --revision "${{ github.sha }}"' in workflow
    assert "retrieval-history/*.json" in workflow
    assert 'tee -a "$GITHUB_STEP_SUMMARY"' in workflow
