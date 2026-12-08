"""验证同一运行内重复执行图评测的顺序及计分。"""

import json
import logging
import threading
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from querypilot.evaluation.api import export_public, run_graph
from querypilot.runtime.api import task_run
from querypilot.sql_generation.api import GeneratedSql

from test_graph_eval import MATCHING_SQL, _cases, _run_config, _sample_run
from test_graph_agentic_source import ScriptedChatModel, _search
from test_graph_eval_agentic import ORDER_QUERY, SQL, _case, _evaluation, _retrieve
from test_graph_knowledge_source import ORDERS_TABLE, SHOP_SCOPE
from test_graph_retrieval_source import _recording_table_reader


def test_repeated_graph_eval_records_every_pass_and_counts_matches_across_all_repeats(tmp_path):
    gold = "SELECT name FROM items ORDER BY id"
    cases = [dict(case, SQL=gold, frozen=case["question_id"] == 4) for case in _cases(4)]
    cases[1]["question_id"] = cases[0]["question_id"]
    path, settings = _sample_run(tmp_path, cases)
    predictions = iter([gold, gold, gold, "SELECT name FROM items WHERE id = 1",
                        gold, "SELECT id, name FROM items ORDER BY id", None, gold])
    questions = []

    def generate(question, *_):
        questions.append(question)
        sql = next(predictions)
        if sql is None:
            raise RuntimeError("假模型未生成预测")
        return GeneratedSql(sql)

    report = run_graph(path, settings, generator=generate, repeats=2)

    records = report["records"]
    assert questions == ["q1", "q2", "q3", "q4"] * 2
    assert report["repeats"] == 2
    assert [record["repeat"] for record in records] == [1] * 4 + [2] * 4
    assert [record["graph_run_id"] for record in records] == [f"{report['run_id']}:case:{i}" for i in range(1, 9)]
    assert records[6]["outcome"] == "error"
    assert report["summary"]["total"] == 8
    assert report["repeat_summary"] == {
        "by_repeat": [
            {"repeat": 1, "non_frozen": {"cases": 3, "strict_matched": 3, "content_matched": 3},
             "frozen": {"cases": 1, "strict_matched": 0, "content_matched": 0}},
            {"repeat": 2, "non_frozen": {"cases": 3, "strict_matched": 1, "content_matched": 2},
             "frozen": {"cases": 1, "strict_matched": 1, "content_matched": 1}},
        ],
        "mean_and_range": {
            "non_frozen": {"strict_matched": {"mean": 2.0, "min": 1, "max": 3},
                           "content_matched": {"mean": 2.5, "min": 2, "max": 3}},
            "frozen": {"strict_matched": {"mean": 0.5, "min": 0, "max": 1},
                       "content_matched": {"mean": 0.5, "min": 0, "max": 1}},
        },
        "pass_k": {"cases": 3, "strict_matched": 1, "content_matched": 2},
    }


def test_cli_repeats_are_recorded_and_exported(tmp_path, monkeypatch, capsys):
    from querypilot.entrypoints import cli
    from querypilot.evaluation.sql import api as evaluation_api

    path, settings = _sample_run(tmp_path, _cases(2))
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(evaluation_api, "generate_sql", lambda *_: GeneratedSql(MATCHING_SQL))

    assert cli.main(["eval", "graph", "--cases", str(path), "--repeats", "2"]) == 0

    summary = json.loads(capsys.readouterr().out)
    run_dir = Path(summary["output_file"]).parents[1]
    public = export_public(run_dir, tmp_path / "public.json")
    assert summary["repeats"] == public["repeats"] == _run_config(settings, summary["run_id"])["repeats"] == 2
    assert [record["repeat"] for record in public["records"]] == [1, 1, 2, 2]


@pytest.mark.parametrize("value", [0, -1, False, 1.5, "2"])
def test_invalid_repeats_fail_before_starting_an_api_run(tmp_path, value):
    path, settings = _sample_run(tmp_path, _cases(1))

    with pytest.raises(ValueError, match="repeats"):
        run_graph(path, settings, repeats=value, generator=lambda *_: GeneratedSql(MATCHING_SQL))

    assert not settings.artifacts_dir.exists()


@pytest.mark.parametrize("value", ["0", "-1", "1.5"])
def test_invalid_repeats_fail_at_cli_parsing(tmp_path, monkeypatch, capsys, value):
    from querypilot.entrypoints import cli

    path, settings = _sample_run(tmp_path, _cases(1))
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    with pytest.raises(SystemExit) as exc:
        cli.main(["eval", "graph", "--cases", str(path), "--repeats", value])

    assert exc.value.code == 2
    assert "参数不合法" in capsys.readouterr().err
    assert not settings.artifacts_dir.exists()


def test_single_repeat_keeps_the_single_run_report_shape(tmp_path):
    path, settings = _sample_run(tmp_path, _cases(1))

    report = run_graph(path, settings, generator=lambda *_: GeneratedSql(MATCHING_SQL))

    assert report["repeats"] == 1
    assert "repeat_summary" not in report
    assert "repeat" not in report["records"][0]
    assert report["records"][0]["graph_run_id"] == f"{report['run_id']}:case:1"
    assert report["summary"]["total"] == 1


def test_repeats_wait_for_each_round_and_keep_its_worker_concurrency(tmp_path):
    path, settings = _sample_run(tmp_path, _cases(2))
    barrier = threading.Barrier(2, timeout=5)

    def generate(*_):
        barrier.wait()
        return GeneratedSql(MATCHING_SQL)

    report = run_graph(path, settings, generator=generate, workers=3, repeats=2)

    assert all(record["outcome"] == "matched" for record in report["records"])
    run_dir, = settings.artifacts_dir.glob(f"runs/evaluation/*/{report['run_id']}")
    events = [json.loads(line) for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    cases = [event for event in events if event["event"] in ("eval_case_started", "eval_case_finished")]
    assert [(event["event"], event["repeat"]) for event in cases] == [
        (kind, repeat) for repeat in (1, 2) for kind in ["eval_case_started"] * 2 + ["eval_case_finished"] * 2
    ]
    assert [event["completed_cases"] for event in cases if event["event"] == "eval_case_finished"] == [1, 2, 3, 4]
    assert all(event["total_cases"] == 4 for event in cases)


def test_interrupt_at_the_end_of_a_round_does_not_start_the_next_round(tmp_path):
    path, settings = _sample_run(tmp_path, _cases(2))
    calls = []

    def generate(question, *_):
        calls.append(question)
        return GeneratedSql(MATCHING_SQL)

    class InterruptAtRoundBoundary(logging.Filter):
        def filter(self, record):
            if record.msg == "eval_case_finished" and record.completed_cases == 2:
                raise KeyboardInterrupt
            return True

    with pytest.raises(KeyboardInterrupt):
        with task_run("evaluation", settings, command="graph", private=True) as context:
            context.logger.addFilter(InterruptAtRoundBoundary())
            run_graph(path, settings, generator=generate, repeats=2, run_context=context)

    assert calls == ["q1", "q2"]


def test_agentic_repeats_keep_each_attempts_searches_separate(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1)])
    model = ScriptedChatModel(_search(ORDER_QUERY), AIMessage(content=SQL), AIMessage(content=SQL))

    report = run_graph(cases, settings, context_source="agentic", chat_model=model, repeats=2,
                       knowledge_scopes={"shop": SHOP_SCOPE}, relevant_tables={1: ["orders"]}, retriever=_retrieve,
                       table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))

    first, second = report["records"]
    assert (first["repeat"], first["search_count"], first["model_calls"]) == (1, 1, 2)
    assert (second["repeat"], second["search_count"], second["model_calls"]) == (2, 0, 1)
    assert report["retrieval_trace"]["search_count_distribution"] == {"0": 1, "1": 1}
    assert report["repeat_summary"]["pass_k"]["strict_matched"] == 1


def test_repeats_recognize_a_legacy_frozen_set_from_its_manifest(tmp_path):
    path, settings = _sample_run(tmp_path, _cases(2))
    original = path.read_bytes()
    path.with_name(f"{path.stem}_manifest.json").write_text(
        json.dumps({"preflight": {"max_rows": 10000}, "question_ids": [1, 2]}), encoding="utf-8",
    )
    generator = lambda *_: GeneratedSql(MATCHING_SQL)

    repeated = run_graph(path, settings, generator=generator, repeats=2)
    single = run_graph(path, settings, generator=generator)

    assert all(record["frozen"] is True for record in repeated["records"])
    assert repeated["repeat_summary"]["pass_k"] == {"cases": 0, "strict_matched": 0, "content_matched": 0}
    assert repeated["repeat_summary"]["by_repeat"][0]["frozen"]["strict_matched"] == 2
    assert "frozen" not in single["records"][0]
    assert path.read_bytes() == original
