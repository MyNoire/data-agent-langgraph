"""经 ToolNode 发起一次 tool 调用，验证模型从检索 tool 拿到什么。只替换检索和表 Chunk 读取，不联网。

ToolNode 在这里直接充当调用方；agentic 查询图里的调用见 test_graph_agentic_source.py。
"""

import json
import re
from typing import Annotated, TypedDict

import langsmith
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langsmith.run_helpers import get_current_run_tree
from langsmith.utils import get_env_var, tracing_is_enabled

from querypilot.querying.api import QueryContext, SearchOutcome, start_serving
from querypilot.retrieval.api import RetrievalRequest

from test_graph_knowledge_source import CUSTOMERS_TABLE, ORDERS_TABLE, _hit
from test_graph_retrieval_source import ORDERS_HITS, _recording_retriever, _recording_table_reader
from test_serving_startup import CLUB_SCOPE, SHOP_SCOPE, execute_sql, prepare_serving

ORDERS_CONTEXT = '''表 "orders"
  表用途: 记录客户下的订单及金额。
  记录粒度: 一笔订单。
  字段目录: "id", "customer_id", "total"
  主键: "id"
  外键: "customer_id" → "customers" ("id")
  列 "total" REAL: 订单金额，单位为元
  关系 "orders"."customer_id" → "customers"."id": 订单属于该客户。'''

# 只有表 Hit 的表：只有表级几行（与知识来源测试里 customers 的渲染相同）。
CUSTOMERS_CONTEXT = '''表 "customers"
  表用途: 记录客户及其姓名。
  记录粒度: 一位客户。
  字段目录: "id", "name"
  主键: "id"
  外键: 未声明'''


class _AgentState(TypedDict):
    """调用方的运行状态：当前库和对话消息。"""

    database_id: str
    messages: Annotated[list, add_messages]


def _serving(tmp_path) -> QueryContext:
    """按用户端的方式启动：shop 和 club 都已登记、结构与 Active Corpus 一致（见 prepare_serving）。"""
    return start_serving(*prepare_serving(tmp_path))


def _call_tool(tool, context: QueryContext, args: dict, database_id: str = "shop") -> ToolMessage:
    """模拟模型发起一次 tool 调用：args 是模型给的参数，database_id 在运行状态里。返回模型会收到的消息。"""
    builder = StateGraph(_AgentState, context_schema=QueryContext)
    builder.add_node("tools", ToolNode([tool]))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    call = AIMessage(content="", tool_calls=[{"name": tool.name, "args": args, "id": "call-1"}])
    output = builder.compile().invoke({"database_id": database_id, "messages": [call]}, context=context)
    return output["messages"][-1]


def test_model_gives_only_a_query_and_gets_the_knowledge_of_the_current_database(tmp_path):
    """输入：运行状态里是 shop；模型只给 {"query": "order totals"}；检索命中 orders 的一列和一条关系。

    输出：
    - 模型收到的文本里有 orders 的 Retrieval Context，与检索来源逐字相同。
    - 检索收到模型写的查询原文，和运行时 context 里 shop 的 Scope（不是配置里排第一的 club）。
    - 表 Chunk 也按 shop 的 Scope 读，两个 Hit 同属 orders，只读一次。
    """
    from querypilot.querying.api import build_retrieval_tool

    requests, reads = [], []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}))

    message = _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

    assert ORDERS_CONTEXT in message.content
    assert [(request.query, request.scope) for request in requests] == [("order totals", SHOP_SCOPE)]
    assert reads == [(SHOP_SCOPE, ["orders"])]


def test_the_model_sees_query_as_its_only_parameter():
    """输入：构建出的 tool，按 bind_tools 发给模型的格式转换。

    输出：参数只有 query，而且必填；运行时不在里面，库、Scope 和检索配置也都不是参数。
    """
    from querypilot.querying.api import build_retrieval_tool

    parameters = convert_to_openai_tool(build_retrieval_tool())["function"]["parameters"]

    assert list(parameters["properties"]) == ["query"]
    assert parameters["required"] == ["query"]


def test_extra_arguments_from_the_model_change_neither_the_database_nor_the_retrieval_settings(tmp_path):
    """输入：运行状态里是 shop；模型除了 query，还伪造了库、Scope、检索方法、重排、top_k、知识类型和运行时。

    输出：检索收到的请求与只给 query 时完全相同——shop 的 Scope，hybrid + 重排，top_k=10，三种知识类型；
    表 Chunk 也按 shop 读。
    """
    from querypilot.querying.api import build_retrieval_tool

    requests, reads = [], []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}))
    forged = {"query": "order totals", "database_id": "club",
              "scope": {"corpus_id": "c" * 64, "database_id": "club", "schema_version": "d" * 64},
              "method": "lexical", "rerank": False, "top_k": 99, "knowledge_types": ["table"], "runtime": "x"}

    _call_tool(tool, _serving(tmp_path), forged)

    assert requests == [RetrievalRequest(query="order totals", scope=SHOP_SCOPE, method="hybrid", rerank=True,
                                         top_k=10, knowledge_types=["table", "column", "relationship"])]
    assert reads == [(SHOP_SCOPE, ["orders"])]


def test_the_model_also_gets_the_hit_tables_and_a_note_that_the_candidates_may_not_be_enough(tmp_path):
    """输入：检索命中 orders 的一列、一条关系（名次 1、2），以及 customers 的表 Chunk（名次 3）。

    输出：模型收到的文本依次是：命中的表名（按名次先后）、一句固定说明、空行、两张表的 Retrieval Context
    （与检索来源逐字相同，表之间空一行）。没有分数、Chunk ID 或 Scope。
    """
    from querypilot.querying.api import build_retrieval_tool

    hits = [*ORDERS_HITS, _hit(3, ["table", "shop", "main", "customers"], CUSTOMERS_TABLE, "customers")]
    tool = build_retrieval_tool(retriever=_recording_retriever([], hits),
                                table_chunk_reader=_recording_table_reader(
                                    [], {"orders": ORDERS_TABLE, "customers": CUSTOMERS_TABLE}))

    message = _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

    assert message.content == (
        '命中的表: "orders", "customers"\n'
        "以下是与查询最相关的候选知识，不保证足以回答问题。\n"
        "\n"
        f"{ORDERS_CONTEXT}\n"
        "\n"
        f"{CUSTOMERS_CONTEXT}"
    )


def test_the_graph_gets_the_hit_tables_as_a_structured_result(tmp_path):
    """输入：检索命中 orders 的一列、一条关系（名次 1、2），以及 customers 的表 Chunk（名次 3）。

    输出：除了给模型的文本，tool 结果还带一份给图的结构化结果：命中的表按名次先后，与文本表头一致；
    没有失败类别，也不算可以重试。
    """
    from querypilot.querying.api import build_retrieval_tool

    hits = [*ORDERS_HITS, _hit(3, ["table", "shop", "main", "customers"], CUSTOMERS_TABLE, "customers")]
    tool = build_retrieval_tool(retriever=_recording_retriever([], hits),
                                table_chunk_reader=_recording_table_reader(
                                    [], {"orders": ORDERS_TABLE, "customers": CUSTOMERS_TABLE}))

    message = _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

    assert message.artifact == SearchOutcome(tables=("orders", "customers"))
    assert message.artifact.error_type is None
    assert message.artifact.retryable is False


@pytest.mark.parametrize("error_type,retryable", [
    ("input_error", True), ("no_match", True),
    ("scope_not_configured", False), ("knowledge_stale", False), ("database_unavailable", False),
    ("embedding_error", False), ("rerank_error", False), ("connection_failed", False),
    ("configuration_error", False), ("knowledge_state_error", False),
])
def test_only_input_errors_and_no_match_can_be_retried_by_rewriting_the_query(error_type, retryable):
    """输入：各种失败类别。输出：只有 input_error、no_match 算可以改写查询后重试；给模型的文本按同一判断写建议。"""
    assert SearchOutcome(error_type=error_type).retryable is retryable


def test_the_tool_is_not_traced_even_when_the_environment_turns_tracing_on(tmp_path, monkeypatch):
    """输入：环境变量打开 LangSmith 追踪；不编译查询图，只做用户端启动，再经 ToolNode 调用一次 tool。

    输出：检索执行时（ToolNode 的工作线程里）追踪是关的，也没有正在记录的追踪。端点指向本机一个不监听的
    端口：即使追踪没关，也不会把内容传到真实的 LangSmith。
    """
    from querypilot.querying.api import build_retrieval_tool

    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("LANGSMITH_API_KEY", "not-a-real-key")
    get_env_var.cache_clear()            # langsmith 缓存了环境变量的读取结果
    langsmith.configure(enabled=None)    # 回到"按环境变量决定"
    seen = []

    def retriever(request):
        seen.append((tracing_is_enabled(), get_current_run_tree()))
        return _recording_retriever([], ORDERS_HITS)(request)

    try:
        assert tracing_is_enabled() is True
        tool = build_retrieval_tool(retriever=retriever,
                                    table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))

        _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

        assert seen == [(False, None)]
    finally:
        langsmith.configure(enabled=False)
        get_env_var.cache_clear()


def test_a_query_with_no_searchable_words_tells_the_model_to_rewrite_it(tmp_path):
    """输入：模型给的查询只有标点，没有可检索的词。用真实的检索函数，它在连接知识库、调用 Embedding 之前就报错。

    输出：tool 不抛错，返回给模型的文本里有类别 input_error、一句原因，以及"可以改写查询后重试"；
    文本不含查询原文；没有读取表 Chunk。
    """
    from querypilot.querying.api import build_retrieval_tool

    reads = []
    tool = build_retrieval_tool(table_chunk_reader=_recording_table_reader(reads, {}))

    message = _call_tool(tool, _serving(tmp_path), {"query": "¿¡？！"})

    assert "类别: input_error" in message.content
    assert re.search(r"原因: \S", message.content)
    assert "可以改写查询后重试" in message.content
    assert "¿¡？！" not in message.content
    assert message.artifact == SearchOutcome(error_type="input_error")
    assert reads == []


@pytest.mark.parametrize("error_type,reason", [
    ("embedding_error", "Embedding 服务调用失败或返回结果不符合预期"),
    ("rerank_error", "Reranker 服务调用失败或返回结果不符合预期"),
], ids=["embedding", "rerank"])
def test_a_failed_service_call_keeps_its_category_and_tells_the_model_not_to_retry(tmp_path, error_type, reason):
    """输入：检索层报 embedding_error 或 rerank_error（外部服务失败，检索层已归类，消息是固定的安全文本）。

    输出：tool 不抛错，返回给模型的文本里类别沿用检索层的、原因是检索层的消息，
    并明说"不要重试"，不说"可以改写查询后重试"；文本不含查询原文；
    只检索一次，仍是 hybrid + 重排（不退回其他方法，也不自己重试）；没有读取表 Chunk。
    """
    from querypilot.querying.api import build_retrieval_tool
    from querypilot.retrieval.api import KnowledgeRetrievalError

    requests = []

    def failing_retriever(request):
        requests.append(request)
        raise KnowledgeRetrievalError(error_type, reason)

    reads = []
    tool = build_retrieval_tool(retriever=failing_retriever, table_chunk_reader=_recording_table_reader(reads, {}))

    message = _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

    assert f"类别: {error_type}" in message.content
    assert f"原因: {reason}" in message.content
    assert "不要重试" in message.content
    assert "可以改写查询后重试" not in message.content
    assert "order totals" not in message.content
    assert message.artifact == SearchOutcome(error_type=error_type)
    assert [(request.method, request.rerank) for request in requests] == [("hybrid", True)]
    assert reads == []


def test_no_candidates_tells_the_model_to_rewrite_the_query(tmp_path):
    """输入：检索正常返回，但没有任何候选（outcome 为 no_match，hits 为空）；检索层不抛错。

    输出：返回给模型的文本里有类别 no_match、一句原因和"可以改写查询后重试"，没有"命中的表"表头；
    文本不含查询原文；只检索一次（不换方法再查，也不自己重试）；没有读取表 Chunk。
    """
    from querypilot.querying.api import build_retrieval_tool

    requests, reads = [], []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, []),
                                table_chunk_reader=_recording_table_reader(reads, {}))

    message = _call_tool(tool, _serving(tmp_path), {"query": "mars weather"})

    assert "类别: no_match" in message.content
    assert re.search(r"原因: \S", message.content)
    assert "可以改写查询后重试" in message.content
    assert "命中的表: " not in message.content
    assert "mars weather" not in message.content
    assert message.artifact == SearchOutcome(error_type="no_match")
    assert len(requests) == 1
    assert reads == []


def test_a_database_without_an_active_corpus_is_reported_without_retrieving(tmp_path):
    """输入：运行状态里的库是 california_schools，Active Corpus 配置里只有 club 和 shop。

    输出：tool 不抛错，返回给模型的文本里有类别 scope_not_configured、一句原因和"不要重试"，
    不说"可以改写查询后重试"；没有检索（也就没有改用 club 或 shop 的知识），没有读取表 Chunk。
    """
    from querypilot.querying.api import build_retrieval_tool

    requests, reads = [], []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}))

    message = _call_tool(tool, _serving(tmp_path), {"query": "order totals"}, database_id="california_schools")

    assert "类别: scope_not_configured" in message.content
    assert message.artifact == SearchOutcome(error_type="scope_not_configured")
    assert message.artifact.reason == "当前数据库没有配置在用的知识语料"
    assert re.search(r"原因: \S", message.content)
    assert "不要重试" in message.content
    assert "可以改写查询后重试" not in message.content
    assert requests == []
    assert reads == []


@pytest.mark.parametrize("query", ["", "   ", "x" * 2001], ids=["empty", "blank", "over-2000-chars"])
def test_an_empty_or_overlong_query_tells_the_model_to_rewrite_it(tmp_path, query):
    """输入：模型给的查询为空、只有空白，或超过 2000 字。用真实的检索函数，它在连接知识库、调用 Embedding 之前就报错。

    输出：tool 不抛错，也不是框架的传参错误：返回给模型的文本里有类别 input_error、一句原因，以及
    "可以改写查询后重试"；文本不含查询原文；没有读取表 Chunk。
    """
    from querypilot.querying.api import build_retrieval_tool

    reads = []
    tool = build_retrieval_tool(table_chunk_reader=_recording_table_reader(reads, {}))

    message = _call_tool(tool, _serving(tmp_path), {"query": query})

    assert "类别: input_error" in message.content
    assert message.artifact == SearchOutcome(error_type="input_error")
    assert re.search(r"原因: \S", message.content)
    assert "可以改写查询后重试" in message.content
    if query.strip():
        assert query not in message.content
    assert reads == []


def test_a_hit_table_without_its_table_chunk_is_reported_as_a_knowledge_state_error(tmp_path):
    """输入：检索命中 orders 的一列和一条关系，但按 Scope 读表 Chunk 时读不到 orders（读取层按契约略过不存在的表）。

    输出：tool 不抛错，返回给模型的文本里有类别 knowledge_state_error、一句原因和"不要重试"，
    没有"命中的表"表头，也没有只剩列和关系、缺了表级说明的 Context。
    """
    from querypilot.querying.api import build_retrieval_tool

    reads = []

    def reader_without_orders(scope, tables):
        """与 load_table_chunks 的契约一致：Scope 里没有的表不出现在结果里，不报错。"""
        reads.append((scope, tables))
        return {}

    tool = build_retrieval_tool(retriever=_recording_retriever([], ORDERS_HITS), table_chunk_reader=reader_without_orders)

    message = _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

    assert reads == [(SHOP_SCOPE, ["orders"])]
    assert "类别: knowledge_state_error" in message.content
    assert message.artifact == SearchOutcome(error_type="knowledge_state_error")
    assert re.search(r"原因: \S", message.content)
    assert "不要重试" in message.content
    assert "命中的表: " not in message.content
    assert '列 "total"' not in message.content


@pytest.mark.parametrize("args", [{}, {"query": 123}], ids=["missing-query", "query-not-a-string"])
def test_malformed_arguments_get_the_framework_error_and_the_tool_does_not_run(tmp_path, args):
    """输入：模型没给 query，或 query 不是字符串。

    输出：由框架按传参错误回给模型（status 为 error），不是 tool 的失败文本；没有检索，也没有读取表 Chunk。
    不断言框架提示的措辞。
    """
    from querypilot.querying.api import build_retrieval_tool

    requests, reads = [], []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}))

    message = _call_tool(tool, _serving(tmp_path), args)

    assert message.status == "error"
    assert "类别: " not in message.content
    assert message.artifact is None   # 框架回的传参错误没有结构化结果
    assert requests == []
    assert reads == []


def test_an_unexpected_validation_error_inside_the_tool_reaches_the_caller(tmp_path):
    """输入：检索函数内部意外抛出 pydantic 的 ValidationError（例如返回的结果对象不合格），这是程序错误。

    输出：异常抛到调用方，ToolNode 不把它当成模型传参错误、改成消息回给模型；原来的 ValidationError
    在异常链里（抛出的可以是它本身，也可以是由它引起的其他异常）；也没有读取表 Chunk。
    """
    from pydantic import ValidationError

    from querypilot.querying.api import build_retrieval_tool
    from querypilot.retrieval.api import RetrievalResult

    def broken_retriever(request):
        return RetrievalResult.model_validate({"outcome": "matched"})

    reads = []
    tool = build_retrieval_tool(retriever=broken_retriever, table_chunk_reader=_recording_table_reader(reads, {}))

    with pytest.raises(Exception) as caught:
        _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

    chain, error = [], caught.value
    while error is not None:
        chain.append(error)
        error = error.__cause__
    assert any(isinstance(error, ValidationError) for error in chain)   # 原来的错误留在异常链里，便于排查
    assert reads == []


def test_an_unreachable_knowledge_base_is_reported_without_the_connection_string_or_the_query(tmp_path, monkeypatch):
    """输入：用真实的检索和表 Chunk 读取；知识库连接串指向本机一个不监听的端口，里面带账号和密码；
    Embedding 和 Reranker 也指向这个端口（检索在连上知识库之前不会调用它们）。

    输出：tool 不抛错，类别沿用读取层的 connection_failed、不要重试；文本里没有连接串、密码、主机端口，也没有查询原文。
    """
    from querypilot.querying.api import build_retrieval_tool

    for service in ("EMBEDDING", "RERANK"):
        monkeypatch.setenv(f"QUERYPILOT_{service}_BASE_URL", "http://127.0.0.1:9/v1")
        monkeypatch.setenv(f"QUERYPILOT_{service}_MODEL", "not-a-real-model")
        monkeypatch.setenv(f"QUERYPILOT_{service}_API_KEY", "not-a-real-key")
    dsn = "postgresql://querypilot_kb_reader:s3cret-pass@127.0.0.1:9/querypilot_knowledge"
    monkeypatch.setenv("QUERYPILOT_KNOWLEDGE_READ_DSN", dsn)
    monkeypatch.setenv("QUERYPILOT_KNOWLEDGE_CONNECT_TIMEOUT_S", "1")

    message = _call_tool(build_retrieval_tool(), _serving(tmp_path), {"query": "order totals"})

    assert "类别: connection_failed" in message.content
    assert "不要重试" in message.content
    for secret in (dsn, "s3cret-pass", "querypilot_kb_reader", "127.0.0.1", "order totals"):
        assert secret not in message.content


def test_a_failure_while_reading_table_chunks_keeps_its_category_and_tells_the_model_not_to_retry(tmp_path):
    """输入：检索命中 orders；按 Scope 读表 Chunk 时读取层报 connection_failed（消息是固定的安全文本）。

    输出：tool 不抛错，类别沿用 connection_failed、原因是读取层的消息、不要重试；没有"命中的表"表头；
    只检索一次、只读一次（不换来源，也不自己重试）。
    """
    from querypilot.querying.api import build_retrieval_tool
    from querypilot.retrieval.api import KnowledgeRetrievalError

    requests, reads = [], []

    def failing_reader(scope, tables):
        reads.append((scope, tables))
        raise KnowledgeRetrievalError("connection_failed", "无法连接知识库")

    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS), table_chunk_reader=failing_reader)

    message = _call_tool(tool, _serving(tmp_path), {"query": "order totals"})

    assert "类别: connection_failed" in message.content
    assert "原因: 无法连接知识库" in message.content
    assert message.artifact == SearchOutcome(error_type="connection_failed")
    assert "不要重试" in message.content
    assert "命中的表: " not in message.content
    assert len(requests) == 1
    assert reads == [(SHOP_SCOPE, ["orders"])]


_SERVICE_ENV = {
    f"QUERYPILOT_{service}_{name}": value
    for service in ("EMBEDDING", "RERANK")
    for name, value in (("BASE_URL", "http://127.0.0.1:9/v1"), ("MODEL", "not-a-real-model"),
                        ("API_KEY", "not-a-real-key"))
}
_READER_DSN = "postgresql://querypilot_kb_reader:s3cret-pass@127.0.0.1:9/querypilot_knowledge"


_EMBEDDING_ENV = [name for name in _SERVICE_ENV if name.startswith("QUERYPILOT_EMBEDDING_")]
_RERANK_ENV = [name for name in _SERVICE_ENV if name.startswith("QUERYPILOT_RERANK_")]


@pytest.mark.parametrize("unset_env,blocked_module", [
    (_EMBEDDING_ENV, None),
    (_RERANK_ENV, None),
    (["QUERYPILOT_KNOWLEDGE_READ_DSN"], None),
    ([], "openai"),
    ([], "psycopg"),
], ids=["no-embedding-config", "no-rerank-config", "no-reader-dsn", "no-openai-sdk", "no-psycopg-driver"])
def test_missing_configuration_or_dependency_is_reported_as_a_configuration_error(
        tmp_path, monkeypatch, unset_env, blocked_module):
    """输入：用真实的检索和表 Chunk 读取；工作目录换到临时目录（不读开发机的 .env），配置只来自环境变量。
    分别缺 Embedding 配置、Rerank 配置、reader 连接串，或缺 openai SDK、psycopg 驱动；其余配置齐全，
    服务和知识库都指向本机一个不监听的端口（以防哪天改成先联网，测试也不会挂住或连到真实服务）。

    输出：tool 不抛错，返回 configuration_error、不要重试；不是"请修正参数"的框架提示；
    文本不含查询原文、配置值和连接串。
    """
    import sys

    from querypilot.querying.api import build_retrieval_tool

    monkeypatch.chdir(tmp_path)
    configured = {**_SERVICE_ENV, "QUERYPILOT_KNOWLEDGE_READ_DSN": _READER_DSN}
    for name, value in configured.items():
        if name in unset_env:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("QUERYPILOT_KNOWLEDGE_CONNECT_TIMEOUT_S", "1")
    if blocked_module:
        # sys.modules 里的值为 None 时，再导入会抛 ImportError，相当于没装；已加载的子模块也一并屏蔽。
        loaded = [name for name in sys.modules if name.startswith(blocked_module + ".")]
        for module in [blocked_module, *loaded]:
            monkeypatch.setitem(sys.modules, module, None)

    message = _call_tool(build_retrieval_tool(), _serving(tmp_path), {"query": "order totals"})

    assert message.status != "error"
    assert "类别: configuration_error" in message.content
    assert "不要重试" in message.content
    for secret in ("order totals", "not-a-real-key", "not-a-real-model", "127.0.0.1", "s3cret-pass",
                   "querypilot_kb_reader"):
        assert secret not in message.content


def test_a_database_whose_structure_changed_since_its_corpus_was_built_is_stale_and_others_still_work(tmp_path):
    """输入：shop 和 club 都已登记；启动前给 shop 的 orders 加一列，club 不动。

    输出：
    - 对 shop 调用 tool：类别 knowledge_stale、不要重试；不发起检索，也不读表 Chunk。
    - 对 club 调用 tool：照常按 club 的 Scope 检索。
    """
    from querypilot.querying.api import build_retrieval_tool

    path, settings = prepare_serving(tmp_path)
    execute_sql(settings.data_dir / "shop.db", "ALTER TABLE orders ADD COLUMN discount REAL")
    context = start_serving(path, settings)
    requests, reads = [], []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}))

    stale = _call_tool(tool, context, {"query": "order totals"}, database_id="shop")

    assert stale.status != "error"
    assert "类别: knowledge_stale" in stale.content
    assert stale.artifact == SearchOutcome(error_type="knowledge_stale")
    assert "不要重试" in stale.content
    assert requests == [] and reads == []

    _call_tool(tool, context, {"query": "order totals"}, database_id="club")

    assert [request.scope for request in requests] == [CLUB_SCOPE]


def test_a_database_whose_data_changed_but_not_its_structure_is_still_usable(tmp_path):
    """输入：启动前往 shop 里插入、删除几行，不改表结构。

    输出：Schema Version 只算结构，shop 照常按自己的 Scope 检索。
    """
    from querypilot.querying.api import build_retrieval_tool

    path, settings = prepare_serving(tmp_path)
    execute_sql(settings.data_dir / "shop.db", "INSERT INTO customers (id, name) VALUES (1, 'a'), (2, 'b')",
                "INSERT INTO orders (id, customer_id, total) VALUES (1, 1, 9.5)", "DELETE FROM customers WHERE id = 2")
    requests = []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))

    message = _call_tool(tool, start_serving(path, settings), {"query": "order totals"})

    assert ORDERS_CONTEXT in message.content
    assert [request.scope for request in requests] == [SHOP_SCOPE]


def _unregister_shop(data_dir):
    registry = data_dir / "registry.json"
    entries = json.loads(registry.read_text(encoding="utf-8"))
    del entries["shop"]
    registry.write_text(json.dumps(entries), encoding="utf-8")


def _delete_shop_file(data_dir):
    (data_dir / "shop.db").unlink()


def _corrupt_shop_file(data_dir):
    (data_dir / "shop.db").write_bytes(b"this is not a SQLite database" * 100)


def _add_a_view_to_shop(data_dir):
    execute_sql(data_dir / "shop.db", "CREATE VIEW big_orders AS SELECT * FROM orders WHERE total > 100")


@pytest.mark.parametrize("break_shop", [_unregister_shop, _delete_shop_file, _corrupt_shop_file, _add_a_view_to_shop],
                         ids=["not-registered", "file-missing", "extraction-fails", "has-a-view"])
def test_a_database_that_cannot_be_checked_is_unavailable_and_others_still_work(tmp_path, break_shop):
    """输入：启动前让 shop 没法核对——未登记、文件被删、文件不是 SQLite、库里有视图；club 不动。

    输出：
    - 对 shop 调用 tool：类别 database_unavailable、不要重试；不发起检索；文本里没有业务库的路径。
    - 对 club 调用 tool：照常按 club 的 Scope 检索。
    """
    from querypilot.querying.api import build_retrieval_tool

    path, settings = prepare_serving(tmp_path)
    break_shop(settings.data_dir)
    context = start_serving(path, settings)
    requests = []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))

    unavailable = _call_tool(tool, context, {"query": "order totals"}, database_id="shop")

    assert unavailable.status != "error"
    assert "类别: database_unavailable" in unavailable.content
    assert unavailable.artifact == SearchOutcome(error_type="database_unavailable")
    assert "不要重试" in unavailable.content
    assert "shop.db" not in unavailable.content and str(tmp_path) not in unavailable.content
    assert requests == []

    _call_tool(tool, context, {"query": "order totals"}, database_id="club")

    assert [request.scope for request in requests] == [CLUB_SCOPE]


def test_the_structure_is_checked_once_at_startup_without_writing_to_the_database(tmp_path):
    """输入：正常启动；之后给 shop 加一列，再对 shop 调用 tool。

    输出：
    - 启动核对不改业务库：启动前后 shop 的文件逐字节相同。
    - 核对只在启动时做：启动后才改的结构，这次运行里不会让 shop 停用，tool 照常检索。
    """
    from querypilot.querying.api import build_retrieval_tool

    path, settings = prepare_serving(tmp_path)
    shop_file = settings.data_dir / "shop.db"
    before = shop_file.read_bytes()
    context = start_serving(path, settings)
    assert shop_file.read_bytes() == before

    execute_sql(shop_file, "ALTER TABLE orders ADD COLUMN discount REAL")
    requests = []
    tool = build_retrieval_tool(retriever=_recording_retriever(requests, ORDERS_HITS),
                                table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}))

    message = _call_tool(tool, context, {"query": "order totals"})

    assert ORDERS_CONTEXT in message.content
    assert [request.scope for request in requests] == [SHOP_SCOPE]
