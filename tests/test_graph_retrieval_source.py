"""用假 SQL 生成器、假检索器和假表 Chunk 读取验证 retrieval 来源：图用问题检索一次，模型只看到被命中的表。"""

from hashlib import sha256

import httpx
import pytest
from openai import APIStatusError, APITimeoutError

from querypilot.querying.api import QueryContext, build_query_graph
from querypilot.retrieval.api import (
    KnowledgeRetrievalError, KnowledgeScope, RetrievalHit, RetrievalRequest, RetrievalResult,
)
from querypilot.sql_generation.api import GeneratedSql

from test_graph_context_source import _recording_generator, _shop
from test_graph_knowledge_source import ORDERS_FK0, ORDERS_TABLE, ORDERS_TOTAL, SHOP_CHUNKS, SHOP_SCOPE, _hit

QUESTION = "List order totals"

# 固定检索和自主检索采用同一组 HTTP 状态码、错误码和预期请求次数。
MODEL_ERROR_CASES = [
    (400, "bad_response_status_code", 3),
    (400, "invalid_parameter", 1),
    (400, None, 1),
    (401, "invalid_api_key", 1),
    (403, "permission_denied", 1),
    (429, "rate_limit_exceeded", 3),
    (429, "insufficient_quota", 1),
    (429, "unknown_error", 1),
    (429, None, 1),
    (503, "server_error", 3),
]

# 检索只命中 orders 的一列和一条关系；customers 一个 Hit 都没有。
ORDERS_HITS = [
    _hit(1, ["column", "shop", "main", "orders", "total"], ORDERS_TOTAL, "orders", "total"),
    _hit(2, ["relationship", "shop", "main", "orders", 0], ORDERS_FK0),
]


def _result(request: RetrievalRequest, hits: list[RetrievalHit]) -> RetrievalResult:
    """假检索器的返回值：按请求填好范围和配置，hits 原样放进去。"""
    return RetrievalResult(
        request_id="r1", outcome="matched" if hits else "no_match", scope=request.scope, method=request.method,
        query_sha256=sha256(request.query.encode("utf-8")).hexdigest(), top_k=request.top_k,
        knowledge_types=request.knowledge_types, hit_count=len(hits), hits=hits, elapsed_ms=1.0)


def _recording_retriever(requests: list[RetrievalRequest], hits: list[RetrievalHit]):
    """假检索器：把每次收到的请求记进 requests，返回固定的 Hit。"""
    def retriever(request):
        requests.append(request)
        return _result(request, hits)
    return retriever


def _recording_table_reader(reads: list[tuple[KnowledgeScope, list[str]]], table_chunks: dict[str, str]):
    """假表 Chunk 读取：记下收到的 (Scope, 表名列表)，返回其中每张表的表 Chunk。"""
    def reader(scope, tables):
        reads.append((scope, tables))
        return {table: table_chunks[table] for table in tables}
    return reader


def test_retrieval_source_gives_the_model_only_the_tables_its_hits_belong_to(tmp_path):
    """输入：context_source="retrieval"，其他参数用默认值；检索命中 orders 的 total 列和 orders → customers 的关系。

    输出：
    - 检索器收到一个请求：问题原文、shop 的 Scope、hybrid、开启重排、top_k=10。
    - 表 Chunk 读取收到 shop 的 Scope 和 ["orders"]：两个 Hit 都属于 orders，只读一次；customers 没被命中，不读。
    - 模型收到的 Schema 只有 orders 一张表（columns 写法），带命中的列和关系。
    """
    schemas, requests, reads = [], [], []
    graph = build_query_graph(_shop(tmp_path), context_source="retrieval",
                              generator=_recording_generator(schemas, "SELECT total FROM orders ORDER BY id"),
                              retriever=_recording_retriever(requests, ORDERS_HITS),
                              table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}))

    output = graph.invoke({"database_id": "shop", "question": QUESTION},
                          context=QueryContext(knowledge_scopes={"shop": SHOP_SCOPE}))

    assert requests == [RetrievalRequest(query=QUESTION, scope=SHOP_SCOPE, method="hybrid", rerank=True, top_k=10)]
    assert reads == [(SHOP_SCOPE, ["orders"])]
    assert schemas == ['''表 "orders"
  表用途: 记录客户下的订单及金额。
  记录粒度: 一笔订单。
  字段目录: "id", "customer_id", "total"
  主键: "id"
  外键: "customer_id" → "customers" ("id")
  列 "total" REAL: 订单金额，单位为元
  关系 "orders"."customer_id" → "customers"."id": 订单属于该客户。''']
    assert output["result"]["rows"] == [[10.0], [25.5]]


def test_fixed_retrieval_reuses_context_after_model_timeout(tmp_path, monkeypatch):
    """生成 SQL 首次超时后，沿用已组装的上下文重试，检索与读表各执行一次。"""
    requests, reads, inputs = [], [], []

    def generate(question, schema, evidence, settings):
        inputs.append((question, schema, evidence))
        if len(inputs) == 1:
            raise APITimeoutError(request=httpx.Request("POST", "https://model.example.test/v1/chat/completions"))
        return GeneratedSql("SELECT total FROM orders ORDER BY id")

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    graph = build_query_graph(
        _shop(tmp_path), context_source="retrieval", generator=generate,
        retriever=_recording_retriever(requests, ORDERS_HITS),
        table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}),
    )
    output = graph.invoke({"database_id": "shop", "question": QUESTION},
                          context=QueryContext(knowledge_scopes={"shop": SHOP_SCOPE}))

    first, retried = inputs
    assert first == retried
    question, schema, evidence = retried
    assert question == QUESTION and evidence == ""
    assert '表 "orders"' in schema
    assert [request.query for request in requests] == [QUESTION]
    assert reads == [(SHOP_SCOPE, ["orders"])]
    assert output["result"]["rows"] == [[10.0], [25.5]]


def _invoke_with_mock_http(tmp_path, monkeypatch, source, respond):
    """拦截默认生成器发出的 HTTP 请求，保留 SDK 的异常转换和重试行为。"""
    monkeypatch.setattr(httpx.Client, "send", respond)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    settings = _shop(tmp_path).model_copy(update={
        "model_base_url": "https://model.example.test/v1", "model_api_key": "test-key", "model_name": "test-model",
    })
    graph = build_query_graph(
        settings, context_source=source, knowledge_reader=lambda scope: SHOP_CHUNKS,
        retriever=_recording_retriever([], ORDERS_HITS),
        table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}),
    )
    return graph.invoke({"database_id": "shop", "question": QUESTION},
                        context=QueryContext(knowledge_scopes={"shop": SHOP_SCOPE}))


def _model_error_response(request, status, code, attempt):
    """两种模型客户端接收同样的故障响应，每次尝试有独立的请求 ID。"""
    error = {"message": "Model request failed"}
    if code is not None:
        error["code"] = code
    return httpx.Response(status, request=request, headers={"x-request-id": f"req-{attempt}"}, json={"error": error})


@pytest.mark.parametrize(("status", "code", "expected_attempts"), MODEL_ERROR_CASES)
def test_fixed_retrieval_limits_http_attempts_on_service_failure(tmp_path, monkeypatch, status, code, expected_attempts):
    """固定检索的默认生成器只由图层重试，额度耗尽或参数错误时只发一次请求。"""
    requests = []

    def respond(client, request, **kwargs):
        requests.append(request)
        return _model_error_response(request, status, code, len(requests))

    with pytest.raises(APIStatusError) as caught:
        _invoke_with_mock_http(tmp_path, monkeypatch, "retrieval", respond)

    assert len(requests) == expected_attempts
    assert all(request.url.path == "/v1/chat/completions" for request in requests)
    assert caught.value.request_id == f"req-{expected_attempts}"
    assert caught.value.code == code


@pytest.mark.parametrize("source", ["schema", "ddl", "knowledge"])
def test_other_sources_keep_sdk_retries_only(tmp_path, monkeypatch, source):
    """SDK 会重试首次 503，随后收到的特定 400 不触发图层重试。"""
    attempts = 0

    def respond(client, request, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, request=request, json={"error": {"message": "Service unavailable"}})
        return httpx.Response(400, request=request, json={
            "error": {"code": "bad_response_status_code", "message": "Model request failed"},
        })

    with pytest.raises(APIStatusError) as caught:
        _invoke_with_mock_http(tmp_path, monkeypatch, source, respond)

    assert caught.value.code == "bad_response_status_code"
    assert attempts == 2


def test_retrieval_config_can_be_changed_when_the_graph_is_compiled(tmp_path):
    """输入：编译时 method="lexical"、rerank=False。输出：检索请求带着这两项，top_k 仍是 10。"""
    requests = []
    graph = build_query_graph(_shop(tmp_path), context_source="retrieval", method="lexical", rerank=False,
                              generator=_recording_generator([], "SELECT total FROM orders"),
                              retriever=_recording_retriever(requests, ORDERS_HITS),
                              table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))

    graph.invoke({"database_id": "shop", "question": QUESTION},
                 context=QueryContext(knowledge_scopes={"shop": SHOP_SCOPE}))

    assert [(r.method, r.rerank, r.top_k) for r in requests] == [("lexical", False, 10)]


def _failing_retriever(error_type: str):
    """假检索器：总是抛出给定类别的 KnowledgeRetrievalError。"""
    def retriever(request):
        raise KnowledgeRetrievalError(error_type)
    return retriever


@pytest.mark.parametrize(("retriever", "scopes", "expected"), [
    (_recording_retriever([], []), {"shop": SHOP_SCOPE}, "no_match"),
    (_failing_retriever("input_error"), {"shop": SHOP_SCOPE}, "input_error"),
    (_failing_retriever("embedding_error"), {"shop": SHOP_SCOPE}, "embedding_error"),
    (_failing_retriever("rerank_error"), {"shop": SHOP_SCOPE}, "rerank_error"),
    (_recording_retriever([], ORDERS_HITS), {"other": SHOP_SCOPE}, KeyError),
], ids=["no_match", "input_error", "embedding_error", "rerank_error", "no_scope"])
def test_every_retrieval_failure_fails_the_request_before_the_model(tmp_path, retriever, scopes, expected):
    """输入：五种情况——没有命中、查询没有有效词、Embedding 失败、重排失败、对照表里没有当前库。

    输出：请求失败，模型没被调用，不退回其他来源。前四种是 KnowledgeRetrievalError，靠 error_type 区分；
    没有 Scope 是 KeyError。
    """
    schemas = []
    graph = build_query_graph(_shop(tmp_path), context_source="retrieval", retriever=retriever,
                              generator=_recording_generator(schemas, "SELECT total FROM orders"),
                              table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))
    request = {"database_id": "shop", "question": QUESTION}
    context = QueryContext(knowledge_scopes=scopes)

    if expected is KeyError:
        with pytest.raises(KeyError):
            graph.invoke(request, context=context)
    else:
        with pytest.raises(KnowledgeRetrievalError) as caught:
            graph.invoke(request, context=context)
        assert caught.value.error_type == expected
    assert schemas == []


def test_a_hit_table_without_its_table_chunk_fails_as_a_knowledge_state_error_before_the_model(tmp_path):
    """输入：检索命中 orders 的一列和一条关系，但按 Scope 读表 Chunk 时读不到 orders（读取层按契约略过不存在的表）。

    输出：请求以 KnowledgeRetrievalError（knowledge_state_error）失败，与检索 tool 的类别相同；模型没被调用。
    """
    schemas = []
    graph = build_query_graph(_shop(tmp_path), context_source="retrieval",
                              generator=_recording_generator(schemas, "SELECT total FROM orders"),
                              retriever=_recording_retriever([], ORDERS_HITS),
                              table_chunk_reader=lambda scope, tables: {})

    with pytest.raises(KnowledgeRetrievalError) as caught:
        graph.invoke({"database_id": "shop", "question": QUESTION},
                     context=QueryContext(knowledge_scopes={"shop": SHOP_SCOPE}))

    assert caught.value.error_type == "knowledge_state_error"
    assert schemas == []


def test_sql_may_use_a_table_the_retrieval_did_not_hit(tmp_path):
    """输入：检索只命中 orders，模型写的 SQL 查 customers。

    输出：SQL 通过安全检查并执行。允许范围是这个库的全部用户表，不是检索命中的表：检索漏了的表模型
    仍可以用（比如照着外键行猜出来），不能因为检索没命中就拒绝。
    """
    graph = build_query_graph(_shop(tmp_path), context_source="retrieval",
                              generator=_recording_generator([], "SELECT name FROM customers"),
                              retriever=_recording_retriever([], ORDERS_HITS),
                              table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))

    output = graph.invoke({"database_id": "shop", "question": "List customer names"},
                          context=QueryContext(knowledge_scopes={"shop": SHOP_SCOPE}))

    assert output["result"]["rows"] == [["Ada"]]


def test_the_default_readers_can_be_called_the_way_the_graph_calls_them():
    """图的默认检索器和知识读取函数只收到图给的参数（请求，或 Scope 和表名），存储配置要能省略。

    其他测试都换成了假的，这里守住默认值本身：签名对不上时真实运行在第一题就失败。
    """
    from inspect import signature

    from querypilot.retrieval.api import load_scope_chunks, load_table_chunks, retrieve_knowledge

    request = RetrievalRequest(query=QUESTION, scope=SHOP_SCOPE)
    signature(retrieve_knowledge).bind(request)
    signature(load_scope_chunks).bind(SHOP_SCOPE)
    signature(load_table_chunks).bind(SHOP_SCOPE, ["orders"])
