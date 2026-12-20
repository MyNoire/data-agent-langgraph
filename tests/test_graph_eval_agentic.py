"""通过公开评测入口验证自主检索的逐题轨迹与报告。"""

import json
from shutil import copyfile

import httpx
import pytest
from langchain_core.messages import AIMessage
from openai import APITimeoutError, BadRequestError

from querypilot.databases.api import DatabaseRegistry
from querypilot.evaluation.api import export_public, run_graph
from querypilot.retrieval.api import KnowledgeRetrievalError

from test_graph_agentic_source import ScriptedChatModel, _search
from test_graph_context_source import _shop
from test_graph_eval_knowledge import _retrieval_cases
from test_graph_knowledge_source import CUSTOMERS_TABLE, ORDERS_TABLE, SHOP_SCOPE, _hit
from test_graph_retrieval_source import ORDERS_HITS, _recording_table_reader, _result


SQL = "SELECT customers.name, orders.total FROM orders JOIN customers ON orders.customer_id = customers.id ORDER BY orders.id"
ORDER_QUERY = "fixture-private-order-query"
CUSTOMER_QUERY = "fixture-private-customer-query"
CUSTOMER_HITS = [_hit(1, ["table", "shop", "main", "customers"], CUSTOMERS_TABLE, "customers")]


def _case(question_id, *, database_id="shop"):
    return {"question_id": question_id, "db_id": database_id, "question": f"Case {question_id}", "SQL": SQL}


def _evaluation(tmp_path, cases):
    settings = _shop(tmp_path).model_copy(update={"artifacts_dir": tmp_path / "artifacts"})
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases), encoding="utf-8")
    return path, settings


def _retrieve(request):
    return _result(request, {ORDER_QUERY: ORDERS_HITS, CUSTOMER_QUERY: CUSTOMER_HITS}.get(request.query, []))


def _run(cases, settings, model, relevant_tables, *, retriever=_retrieve, scopes=None):
    return run_graph(
        cases, settings, context_source="agentic", chat_model=model,
        knowledge_scopes=scopes or {"shop": SHOP_SCOPE}, relevant_tables=relevant_tables, retriever=retriever,
        table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE, "customers": CUSTOMERS_TABLE}),
    )


def test_agentic_report_separates_retry_from_model_calls_and_searches(tmp_path, monkeypatch):
    """第二次模型调用先失败后恢复，一道题仍只记一次检索和两次模型调用。"""
    class RecoveringModel(ScriptedChatModel):
        def invoke(self, messages):
            if len(self.calls) == 1:
                self.calls.append(list(messages))
                response = httpx.Response(400, request=httpx.Request("POST", "https://model.example.test"),
                                          headers={"x-request-id": "req-private"})
                raise BadRequestError("private-response", response=response, body={"code": "bad_response_status_code"})
            return super().invoke(messages)

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    cases, settings = _evaluation(tmp_path, [_case(1)])
    model = RecoveringModel(_search(ORDER_QUERY), AIMessage(content=SQL))
    report = _run(cases, settings, model, {1: ["orders"]})

    record, = report["records"]
    assert record["outcome"] == "matched"
    assert (record["search_count"], record["model_calls"], record["model_retries"]) == (1, 2, 1)
    assert record["model_failures"] == [{
        "node": "agent", "model_call": 2, "attempt": 1, "error_type": "BadRequestError",
        "http_status": 400, "error_code": "bad_response_status_code", "request_id": "req-private",
    }]
    run_dir = next(settings.artifacts_dir.glob(f"runs/evaluation/*/{report['run_id']}"))
    private = (run_dir / "private/result.json").read_text(encoding="utf-8")
    assert "req-private" in private and "private-response" not in private
    public = export_public(run_dir, tmp_path / "public.json")
    assert "model_failures" not in public["records"][0]
    for text in (json.dumps(public), (run_dir / "events.jsonl").read_text(encoding="utf-8")):
        assert not any(value in text for value in ("req-private", "private-response", ORDER_QUERY, SQL, "Case 1"))


def test_agentic_timeouts_keep_search_and_restart_attempt_numbers_after_tools(tmp_path, monkeypatch):
    """首轮超时后恢复并检索，下一轮超时耗尽。已完成的检索仍只记一次。"""
    class TimingOutModel(ScriptedChatModel):
        def invoke(self, messages):
            self.calls.append(list(messages))
            if len(self.calls) == 2:
                return _search(ORDER_QUERY)
            raise APITimeoutError(request=httpx.Request("POST", "https://model.example.test"))

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    cases, settings = _evaluation(tmp_path, [_case(1)])
    report = _run(cases, settings, TimingOutModel(), {1: ["orders"]})

    record, = report["records"]
    assert record["error_type"] == "APITimeoutError"
    assert record["searches"] == [{"query": ORDER_QUERY, "tables": ["orders"]}]
    assert (record["search_count"], record["model_calls"], record["model_retries"]) == (1, 2, 3)
    assert record["model_failures"] == [
        {"node": "agent", "model_call": call, "attempt": attempt, "error_type": "APITimeoutError"}
        for call, attempt in [(1, 1), (2, 1), (2, 2), (2, 3)]
    ]


def test_agentic_error_can_supply_status_and_request_id_on_response_only(tmp_path):
    """客户端只在异常的响应对象中提供元数据时，保留状态和请求 ID。"""
    class RejectedModel(ScriptedChatModel):
        def invoke(self, messages):
            response = httpx.Response(403, request=httpx.Request("POST", "https://model.example.test"),
                                      headers={"x-request-id": "private-denied"})
            response.raise_for_status()

    cases, settings = _evaluation(tmp_path, [_case(1)])
    record, = _run(cases, settings, RejectedModel(), {1: ["orders"]})["records"]
    assert record["model_failures"] == [{
        "node": "agent", "model_call": 1, "attempt": 1, "error_type": "HTTPStatusError",
        "http_status": 403, "request_id": "private-denied",
    }]


def test_agentic_report_records_when_successive_searches_first_cover_all_tables(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1)])
    model = ScriptedChatModel(_search(ORDER_QUERY), _search(CUSTOMER_QUERY, "call-2"), AIMessage(content=SQL))

    report = _run(cases, settings, model, {1: ["orders", "customers"]})

    record, = report["records"]
    assert (record["search_count"], record["model_calls"]) == (2, 3)
    assert (record["tables_complete"], record["complete_at_search"]) == (True, 2)
    assert record["searches"] == [
        {"query": ORDER_QUERY, "tables": ["orders"]},
        {"query": CUSTOMER_QUERY, "tables": ["customers"]},
    ]
    assert record["execution_match"] is True


def test_agentic_summary_preserves_failed_and_zero_search_cases(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1), _case(2), _case(3), _case(4, database_id="annex"),
                                              _case(5, database_id="annex")])
    annex_path = settings.data_dir / "annex.sqlite"
    copyfile(settings.data_dir / "shop.sqlite", annex_path)
    DatabaseRegistry(settings.data_dir).register("annex", annex_path)

    def retrieve(request):
        if request.query == "failed-search":
            raise KnowledgeRetrievalError("embedding_error", "检索向量不可用")
        return _retrieve(request)

    parallel = AIMessage(content="", tool_calls=[
        {"name": "search_knowledge", "args": {"query": query}, "id": f"call-{index}"}
        for index, query in enumerate((ORDER_QUERY, CUSTOMER_QUERY), start=1)
    ])
    exceeds_budget = AIMessage(content="", tool_calls=[
        {"name": "search_knowledge", "args": {"query": ORDER_QUERY}, "id": f"excess-{index}"}
        for index in range(6)
    ], usage_metadata={"input_tokens": 40, "output_tokens": 15, "total_tokens": 55})
    model = ScriptedChatModel(
        parallel, AIMessage(content=SQL),
        AIMessage(content=SQL),
        _search(ORDER_QUERY), _search(CUSTOMER_QUERY, "call-2"), AIMessage(content="SELECT name, 0 FROM customers"),
        _search("failed-search"),
        exceeds_budget,
    )

    report = _run(cases, settings, model, {1: ["orders", "customers"], 2: [], 3: ["orders"], 4: ["orders"], 5: ["orders"]},
                  retriever=retrieve, scopes={"shop": SHOP_SCOPE, "annex": SHOP_SCOPE.model_copy(update={"database_id": "annex"})})

    parallel_record, zero, first, failed, limit = report["records"]
    assert parallel_record["searches"] == [{"query": ORDER_QUERY, "tables": ["orders"]},
                                           {"query": CUSTOMER_QUERY, "tables": ["customers"]}]
    assert (parallel_record["search_count"], parallel_record["model_calls"], parallel_record["complete_at_search"]) == (2, 2, 2)
    assert (zero["search_count"], zero["tables_complete"], zero["complete_at_search"]) == (0, False, None)
    assert first["complete_at_search"] == 1
    assert failed["searches"] == [{"query": "failed-search", "error_type": "embedding_error"}]
    assert (failed["error_type"], failed["model_calls"]) == ("embedding_error", 1)
    assert (limit["error_type"], limit["search_count"], limit["model_calls"]) == ("retrieval_limit", 0, 1)
    assert (limit["prompt_tokens"], limit["completion_tokens"]) == (40, 15)
    assert report["token_usage"]["prompt_tokens"]["total"] == 40
    assert report["retrieval_trace"] == {
        "search_count_distribution": {"0": 2, "1": 1, "2": 2},
        "mean_search_count": 1.0,
        "zero_search": {"cases": 2, "content_matched": 1},
        "retrieval_limit_cases": 1,
        "potential_over_retrieval_cases": 1,
        "completion_timing": {
            "overall": {
                "first": {"cases": 1, "matched": 0, "content_matched": 0},
                "later": {"cases": 1, "matched": 1, "content_matched": 1},
                "incomplete": {"cases": 3, "matched": 1, "content_matched": 1},
            },
            "by_database": {
                "shop": {
                    "first": {"cases": 1, "matched": 0, "content_matched": 0},
                    "later": {"cases": 1, "matched": 1, "content_matched": 1},
                    "incomplete": {"cases": 1, "matched": 1, "content_matched": 1},
                },
                "annex": {
                    "first": {"cases": 0, "matched": 0, "content_matched": 0},
                    "later": {"cases": 0, "matched": 0, "content_matched": 0},
                    "incomplete": {"cases": 2, "matched": 0, "content_matched": 0},
                },
            },
        },
    }


def test_agentic_run_publishes_only_trace_counts_and_records_its_configuration(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1)])
    search = _search(ORDER_QUERY)
    search.usage_metadata = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    final = AIMessage(content=SQL, usage_metadata={"input_tokens": 20, "output_tokens": 4, "total_tokens": 24})

    report = _run(cases, settings, ScriptedChatModel(search, final), {1: ["orders"]})
    run_dir = next(settings.artifacts_dir.glob(f"runs/evaluation/*/{report['run_id']}"))
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))["parameters"]
    public = export_public(run_dir, tmp_path / "public.json")
    events_json = (run_dir / "events.jsonl").read_text(encoding="utf-8")
    finished, = [event for line in events_json.splitlines() if (event := json.loads(line))["event"] == "eval_case_finished"]

    assert report["records"][0]["searches"] == [{"query": ORDER_QUERY, "tables": ["orders"]}]
    assert ORDER_QUERY not in events_json
    assert ORDER_QUERY not in (tmp_path / "public.json").read_text(encoding="utf-8")
    assert "searches" not in public["records"][0]
    assert (finished["search_count"], finished["model_calls"]) == (1, 2)
    assert {key: public["records"][0][key] for key in ("search_count", "model_calls", "complete_at_search")} == {
        "search_count": 1, "model_calls": 2, "complete_at_search": 1,
    }
    assert public["retrieval_trace"] == report["retrieval_trace"]
    assert report["token_usage"]["prompt_tokens"]["total"] == 30
    assert report["token_usage"]["completion_tokens"]["total"] == 6
    expected_config = {
        "graph_version": "single-v3", "prompt_version": "agent-v1", "retrieval_limit": 5,
        "method": "hybrid", "rerank": True, "top_k": 10, "structure_format": "columns",
        "schema_render_version": "r5-schema-v3", "knowledge_scopes": {"shop": SHOP_SCOPE.model_dump()},
    }
    for artifact in (config, report, public):
        assert {key: artifact[key] for key in expected_config} == expected_config


@pytest.mark.parametrize("flags", [None, ["--method", "hybrid"], ["--no-rerank"], ["--small-to-big"],
                                   ["--no-rerank", "--rerank"], ["--small-to-big", "--no-small-to-big"]])
def test_cli_rejects_invalid_agentic_options_before_creating_a_run(tmp_path, monkeypatch, flags):
    from querypilot.entrypoints import cli
    from querypilot.evaluation.sql import api as evaluation_api

    cases, settings = _evaluation(tmp_path, [_case(1)])
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr("langchain_openai.ChatOpenAI", lambda **options: ScriptedChatModel(AIMessage(content=SQL)))
    monkeypatch.setattr(evaluation_api, "retrieve_knowledge", _retrieve)
    args = ["eval", "graph", "--cases", str(cases), "--context-source", "agentic"]
    if flags is not None:
        args.extend(["--retrieval-cases", str(_retrieval_cases(tmp_path, [SHOP_SCOPE])), *flags])

    with pytest.raises(SystemExit) as error:
        cli.main(args)

    assert error.value.code == 2
    assert not settings.artifacts_dir.exists()


def test_cli_runs_agentic_with_the_retrieval_cases(tmp_path, monkeypatch, capsys):
    from querypilot.entrypoints import cli
    from querypilot.evaluation.sql import api as evaluation_api

    cases, settings = _evaluation(tmp_path, [_case(1)])
    model = ScriptedChatModel(_search(ORDER_QUERY), AIMessage(content=SQL))
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr("langchain_openai.ChatOpenAI", lambda **options: model)
    monkeypatch.setattr(evaluation_api, "retrieve_knowledge", _retrieve)
    monkeypatch.setattr(evaluation_api, "load_table_chunks", _recording_table_reader([], {"orders": ORDERS_TABLE}))

    assert cli.main(["eval", "graph", "--cases", str(cases), "--context-source", "agentic",
                     "--retrieval-cases", str(_retrieval_cases(tmp_path, [SHOP_SCOPE]))]) == 0

    output = capsys.readouterr()
    summary = json.loads(output.out)
    assert summary["retrieval_trace"]["search_count_distribution"] == {"1": 1}
    assert summary["knowledge_scopes"] == {"shop": SHOP_SCOPE.model_dump()}
    assert ORDER_QUERY not in output.out and ORDER_QUERY not in output.err


def test_agentic_run_counts_a_model_call_that_raises_before_returning_a_reply(tmp_path):
    class UnavailableModel(ScriptedChatModel):
        def invoke(self, messages):
            raise ConnectionError("模型不可用")

    cases, settings = _evaluation(tmp_path, [_case(1)])
    report = _run(cases, settings, UnavailableModel(), {1: ["orders"]})

    record, = report["records"]
    assert (record["error_type"], record["model_calls"], record["search_count"]) == ("ConnectionError", 1, 0)
    assert record["model_retries"] == 0
    assert record["model_failures"] == [
        {"node": "agent", "model_call": 1, "attempt": 1, "error_type": "ConnectionError"},
    ]
    assert record["prompt_tokens"] is None and record["completion_tokens"] is None


def test_agentic_run_only_needs_embedding_configuration_for_cases_that_search(tmp_path, monkeypatch):
    def unavailable_embedder():
        raise ImportError("Embedding 依赖不可用")

    monkeypatch.setattr("querypilot.retrieval.api.EmbeddingSettings", unavailable_embedder)
    cases, settings = _evaluation(tmp_path, [_case(1), _case(2)])
    model = ScriptedChatModel(AIMessage(content=SQL), _search(ORDER_QUERY))

    report = run_graph(cases, settings, context_source="agentic", chat_model=model,
                       knowledge_scopes={"shop": SHOP_SCOPE}, relevant_tables={1: ["orders"], 2: ["orders"]})

    direct, failed = report["records"]
    assert (direct["outcome"], direct["search_count"]) == ("matched", 0)
    assert (failed["error_type"], failed["search_count"]) == ("configuration_error", 1)
    assert failed["searches"] == [{"query": ORDER_QUERY, "error_type": "configuration_error"}]


def test_public_agentic_report_does_not_include_search_text_repeated_in_generated_sql(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1)])
    sql = f"SELECT name, '{ORDER_QUERY}' FROM customers"
    report = _run(cases, settings, ScriptedChatModel(_search(ORDER_QUERY), AIMessage(content=sql)), {1: ["orders"]})
    run_dir = next(settings.artifacts_dir.glob(f"runs/evaluation/*/{report['run_id']}"))

    assert report["records"][0]["predicted_sql"] == sql
    output = tmp_path / "public.json"
    export_public(run_dir, output)

    assert ORDER_QUERY not in output.read_text(encoding="utf-8")


def test_public_agentic_report_rebuilds_trace_summary_from_safe_fields(tmp_path):
    source = tmp_path / "input.json"
    source.write_text(json.dumps({"context_source": "agentic", "retrieval_trace": {"searches": [ORDER_QUERY]},
                                  "records": [{"database_id": "shop", "search_count": 1, "model_calls": ORDER_QUERY,
                                               "complete_at_search": None, "content_match": True,
                                               "execution_match": True}]}), encoding="utf-8")
    output = tmp_path / "public.json"
    public = export_public(source, output)

    assert public["retrieval_trace"]["search_count_distribution"] == {"1": 1}
    assert ORDER_QUERY not in output.read_text(encoding="utf-8")


def test_agentic_run_rejects_a_scope_for_a_different_database_before_creating_a_run(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1)])
    model = ScriptedChatModel(AIMessage(content=SQL))
    wrong_scope = SHOP_SCOPE.model_copy(update={"database_id": "annex"})

    with pytest.raises(ValueError, match="does not match"):
        _run(cases, settings, model, {1: ["orders"]}, scopes={"shop": wrong_scope})

    assert not settings.artifacts_dir.exists()
    assert model.calls == []


def test_agentic_report_keeps_parallel_tool_results_when_one_call_raises(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1)])

    def retrieve(request):
        if request.query == CUSTOMER_QUERY:
            raise OSError("检索意外失败")
        return _retrieve(request)

    batch = AIMessage(content="", tool_calls=[
        {"name": "search_knowledge", "args": {"query": query}, "id": f"call-{index}"}
        for index, query in enumerate((ORDER_QUERY, CUSTOMER_QUERY), start=1)
    ])
    report = _run(cases, settings, ScriptedChatModel(batch), {1: ["orders"]}, retriever=retrieve)

    record, = report["records"]
    assert (record["search_count"], record["complete_at_search"], record["error_type"]) == (2, 1, "OSError")
    assert record["searches"] == [{"query": ORDER_QUERY, "tables": ["orders"]},
                                  {"query": CUSTOMER_QUERY, "error_type": "OSError"}]


def test_agentic_empty_relevant_set_is_covered_after_the_first_search(tmp_path):
    cases, settings = _evaluation(tmp_path, [_case(1)])
    model = ScriptedChatModel(_search("no-match"), _search(ORDER_QUERY, "call-2"), AIMessage(content=SQL))

    report = _run(cases, settings, model, {1: []})

    record, = report["records"]
    assert (record["search_count"], record["complete_at_search"]) == (2, 1)
