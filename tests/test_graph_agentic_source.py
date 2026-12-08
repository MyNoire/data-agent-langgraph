"""用脚本化假模型、假检索与临时 SQLite 验证自主检索查询图的契约。"""

import langsmith
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langsmith.utils import get_env_var, tracing_is_enabled

from querypilot.databases.api import SqlRejected
from querypilot.querying.api import AgentLimitError, QueryContext, build_query_graph
from querypilot.retrieval.api import KnowledgeRetrievalError

from test_graph_context_source import _shop
from test_graph_knowledge_source import ORDERS_TABLE, SHOP_SCOPE
from test_graph_retrieval_source import ORDERS_HITS, _recording_retriever, _recording_table_reader, _result

QUESTION = "List order totals"


class ScriptedChatModel:
    """假聊天模型：按顺序返回写好的回复，并记下每次收到的消息。

    只实现图用到的两个方法：bind_tools（记下绑定的 tool，返回自己）和 invoke。
    """

    def __init__(self, *replies: AIMessage):
        self.replies = list(replies)
        self.calls: list[list] = []
        self.bound_tools: list = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = list(tools)
        return self

    def invoke(self, messages, config=None, **kwargs):
        self.calls.append(list(messages))
        return self.replies.pop(0)


def _search(query: str, call_id: str = "call-1") -> AIMessage:
    """模型的一条回复：调用一次 search_knowledge。"""
    return AIMessage(content="", tool_calls=[{"name": "search_knowledge", "args": {"query": query}, "id": call_id}])


def _context() -> QueryContext:
    return QueryContext(knowledge_scopes={"shop": SHOP_SCOPE})


def test_the_model_searches_once_then_its_sql_is_checked_and_executed(tmp_path):
    """输入：context_source="agentic"。模型第 1 次回复调用 search_knowledge("order totals")，
    第 2 次回复（不带 tool 调用）是 SQL。检索命中 orders。

    输出：
    - 模型第 1 次只看到系统提示和问题，没有任何表结构。
    - 检索收到模型写的查询和 shop 的 Scope（系统注入）。
    - 模型第 2 次看到自己那次调用的 tool 结果，里面有 orders 的 Retrieval Context。
    - 模型交出的 SQL 经过 AST 检查和只读执行，图输出 sql 和 result。
    - 模型一共只被调用 2 次。
    """
    requests, reads = [], []
    model = ScriptedChatModel(_search("order totals"), AIMessage(content="SELECT total FROM orders ORDER BY id"))
    graph = build_query_graph(_shop(tmp_path), context_source="agentic", chat_model=model,
                              retriever=_recording_retriever(requests, ORDERS_HITS),
                              table_chunk_reader=_recording_table_reader(reads, {"orders": ORDERS_TABLE}))

    output = graph.invoke({"database_id": "shop", "question": QUESTION}, context=_context())

    first, second = model.calls
    assert [type(message) for message in first] == [SystemMessage, HumanMessage]
    assert first[1].content == QUESTION
    assert [(request.query, request.scope) for request in requests] == [("order totals", SHOP_SCOPE)]
    assert isinstance(second[-1], ToolMessage)
    assert '表 "orders"' in second[-1].content
    assert set(output) == {"sql", "result"}
    assert output["sql"].startswith("SELECT total FROM orders ORDER BY id")
    assert output["result"]["rows"] == [[10.0], [25.5]]


def test_the_model_can_submit_sql_without_searching(tmp_path):
    requests = []
    model = ScriptedChatModel(AIMessage(content="SELECT name FROM customers"))
    graph = build_query_graph(
        _shop(tmp_path),
        context_source="agentic",
        chat_model=model,
        retriever=_recording_retriever(requests, ORDERS_HITS),
    )

    output = graph.invoke({"database_id": "shop", "question": "List customer names"}, context=_context())

    assert requests == []
    assert output["result"]["rows"] == [["Ada"]]


def test_the_model_can_submit_sql_in_a_markdown_fence(tmp_path):
    model = ScriptedChatModel(AIMessage(content="```sql\nSELECT name FROM customers\n```"))
    graph = build_query_graph(_shop(tmp_path), context_source="agentic", chat_model=model)

    output = graph.invoke({"database_id": "shop", "question": "List customer names"}, context=_context())

    assert output["sql"].startswith("SELECT name FROM customers")
    assert output["result"]["rows"] == [["Ada"]]


@pytest.mark.parametrize(
    ("final_usage", "expected"),
    [
        ({"input_tokens": 30, "output_tokens": 6, "total_tokens": 36}, (47, 6)),
        (None, (None, None)),
    ],
)
def test_the_graph_reports_usage_across_all_model_replies(tmp_path, final_usage, expected):
    search = _search("order totals")
    search.usage_metadata = {"input_tokens": 17, "output_tokens": 0, "total_tokens": 17}
    model = ScriptedChatModel(search, AIMessage(content="SELECT total FROM orders", usage_metadata=final_usage))
    graph = build_query_graph(
        _shop(tmp_path),
        context_source="agentic",
        chat_model=model,
        retriever=_recording_retriever([], ORDERS_HITS),
        table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}),
    )

    updates = graph.stream({"database_id": "shop", "question": QUESTION}, context=_context(), stream_mode="updates")
    generated, = [delta for part in updates for delta in part.values() if "generated_sql" in delta]

    assert (generated["prompt_tokens"], generated["completion_tokens"]) == expected


@pytest.mark.parametrize("temperature", [None, 0])
def test_the_default_chat_model_uses_the_configured_connection_and_does_not_retry(tmp_path, monkeypatch, temperature):
    class UnavailableModel(ScriptedChatModel):
        def invoke(self, messages):
            self.calls.append(list(messages))
            raise ConnectionError("fake model unavailable")

    options = {}
    model = UnavailableModel()

    def fake_chat_openai(**kwargs):
        options.update(kwargs)
        return model

    monkeypatch.setattr("langchain_openai.ChatOpenAI", fake_chat_openai)
    settings = _shop(tmp_path).model_copy(update={
        "model_name": "test-model",
        "model_base_url": "https://model.example.test/v1",
        "model_api_key": "test-key",
        "model_temperature": temperature,
    })
    graph = build_query_graph(settings, context_source="agentic")

    with pytest.raises(ConnectionError, match="fake model unavailable"):
        graph.invoke({"database_id": "shop", "question": QUESTION}, context=_context())

    expected = {
        "model": "test-model",
        "base_url": "https://model.example.test/v1",
        "api_key": "test-key",
        "timeout": 60,
        "max_retries": 0,
    }
    if temperature is not None:
        expected["temperature"] = temperature
    assert options == expected
    assert len(model.calls) == 1


@pytest.mark.parametrize("reply", ["", "No order data is available."])
def test_the_graph_rejects_a_final_reply_that_is_not_sql(tmp_path, reply):
    model = ScriptedChatModel(AIMessage(content=reply))
    graph = build_query_graph(_shop(tmp_path), context_source="agentic", chat_model=model)

    with pytest.raises(SqlRejected):
        graph.invoke({"database_id": "shop", "question": QUESTION}, context=_context())


def test_knowledge_scope_is_absent_from_agentic_graph_state(tmp_path):
    model = ScriptedChatModel(_search("order totals"), AIMessage(content="SELECT total FROM orders"))
    graph = build_query_graph(
        _shop(tmp_path),
        context_source="agentic",
        chat_model=model,
        retriever=_recording_retriever([], ORDERS_HITS),
        table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}),
    )

    states = list(graph.stream({"database_id": "shop", "question": QUESTION}, context=_context(), stream_mode="values"))

    assert states[-1]["result"]["row_count"] == 2
    for state in states:
        assert SHOP_SCOPE.corpus_id not in repr(state)
        assert SHOP_SCOPE.schema_version not in repr(state)


def test_agentic_rejects_small_to_big_at_compile_time(tmp_path):
    with pytest.raises(ValueError, match="small_to_big only applies"):
        build_query_graph(_shop(tmp_path), context_source="agentic", small_to_big=True, chat_model=ScriptedChatModel())


def test_building_an_agentic_graph_turns_langsmith_tracing_off(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING_V2", "true")
    get_env_var.cache_clear()
    langsmith.configure(enabled=None)
    try:
        assert tracing_is_enabled() is True

        build_query_graph(_shop(tmp_path), context_source="agentic", chat_model=ScriptedChatModel())

        assert tracing_is_enabled() is False
    finally:
        langsmith.configure(enabled=False)
        get_env_var.cache_clear()


def test_missing_knowledge_scope_ends_the_request_before_the_model_can_answer(tmp_path):
    requests = []
    model = ScriptedChatModel(
        _search("order totals"),
        AIMessage(content="SELECT total FROM orders ORDER BY id"),
    )
    graph = build_query_graph(
        _shop(tmp_path),
        context_source="agentic",
        chat_model=model,
        retriever=_recording_retriever(requests, ORDERS_HITS),
    )

    with pytest.raises(KnowledgeRetrievalError, match="当前数据库没有配置在用的知识语料") as caught:
        graph.invoke({"database_id": "shop", "question": QUESTION}, context=QueryContext(knowledge_scopes={}))

    assert caught.value.error_type == "scope_not_configured"
    assert len(model.calls) == 1
    assert requests == []


@pytest.mark.parametrize(
    ("first_query", "error_type", "expected_queries"),
    [
        ("sales overview", "no_match", ["sales overview", "order totals"]),
        ("", "input_error", ["order totals"]),
    ],
    ids=["no-match", "input-error"],
)
def test_the_model_can_rewrite_a_query_after_a_retryable_search_failure(tmp_path, first_query, error_type, expected_queries):
    queries = []

    def retrieve(request):
        queries.append(request.query)
        return _result(request, ORDERS_HITS if request.query == "order totals" else [])

    model = ScriptedChatModel(
        _search(first_query, "call-1"),
        _search("order totals", "call-2"),
        AIMessage(content="SELECT total FROM orders ORDER BY id"),
    )
    graph = build_query_graph(
        _shop(tmp_path),
        context_source="agentic",
        chat_model=model,
        retriever=retrieve,
        table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}),
    )

    output = graph.invoke({"database_id": "shop", "question": QUESTION}, context=_context())

    first_tool_reply = model.calls[1][-1]
    assert isinstance(first_tool_reply, ToolMessage)
    assert first_tool_reply.tool_call_id == "call-1"
    assert f"类别: {error_type}" in first_tool_reply.content
    assert queries == expected_queries
    assert output["result"]["rows"] == [[10.0], [25.5]]


def test_the_first_nonretryable_search_failure_in_a_batch_ends_the_request(tmp_path):
    failures = {
        "order totals": ("embedding_error", "无法获取检索向量"),
        "customer names": ("rerank_error", "无法重排候选"),
    }

    def retrieve(request):
        raise KnowledgeRetrievalError(*failures[request.query])

    batch = AIMessage(content="", tool_calls=[
        {"name": "search_knowledge", "args": {}, "id": "invalid-call"},
        {"name": "search_knowledge", "args": {"query": "order totals"}, "id": "call-1"},
        {"name": "search_knowledge", "args": {"query": "customer names"}, "id": "call-2"},
    ])
    model = ScriptedChatModel(batch, AIMessage(content="SELECT total FROM orders"))
    graph = build_query_graph(_shop(tmp_path), context_source="agentic", chat_model=model, retriever=retrieve)

    with pytest.raises(KnowledgeRetrievalError, match="无法获取检索向量") as caught:
        graph.invoke({"database_id": "shop", "question": QUESTION}, context=_context())

    assert caught.value.error_type == "embedding_error"
    assert len(model.calls) == 1


@pytest.mark.parametrize("parallel_history", [False, True], ids=["single-calls", "parallel-calls"])
def test_a_batch_that_would_exceed_the_search_limit_is_rejected_before_any_call_runs(tmp_path, parallel_history):
    requests = []
    executed_queries = ["order totals", "orders by customer", "order amounts", "customers"]
    earlier_replies = [_search(query, f"call-{index}") for index, query in enumerate(executed_queries, start=1)]
    if parallel_history:
        earlier_replies = [AIMessage(content="", tool_calls=[reply.tool_calls[0] for reply in earlier_replies])]
    excess_batch = AIMessage(content="", tool_calls=[
        {"name": "search_knowledge", "args": {"query": "order IDs"}, "id": "call-5"},
        {"name": "search_knowledge", "args": {"query": "customer IDs"}, "id": "call-6"},
    ])
    model = ScriptedChatModel(*earlier_replies, excess_batch, AIMessage(content="SELECT total FROM orders"))
    graph = build_query_graph(
        _shop(tmp_path),
        context_source="agentic",
        chat_model=model,
        retriever=_recording_retriever(requests, ORDERS_HITS),
        table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}),
    )

    with pytest.raises(AgentLimitError) as caught:
        graph.invoke({"database_id": "shop", "question": QUESTION}, context=_context())

    assert caught.value.error_type == "retrieval_limit"
    assert sorted(request.query for request in requests) == sorted(executed_queries)
    assert len(model.calls) == len(earlier_replies) + 1


def test_the_model_can_use_exactly_five_searches_then_submit_sql(tmp_path):
    requests = []
    first_queries = ["order IDs", "order amounts", "customers", "orders by customer"]
    first_batch = AIMessage(content="", tool_calls=[
        {"name": "search_knowledge", "args": {"query": query}, "id": f"call-{index}"}
        for index, query in enumerate(first_queries, start=1)
    ])
    model = ScriptedChatModel(
        first_batch,
        _search("order totals", "call-5"),
        AIMessage(content="SELECT total FROM orders ORDER BY id"),
    )
    graph = build_query_graph(
        _shop(tmp_path),
        context_source="agentic",
        chat_model=model,
        retriever=_recording_retriever(requests, ORDERS_HITS),
        table_chunk_reader=_recording_table_reader([], {"orders": ORDERS_TABLE}),
    )

    output = graph.invoke({"database_id": "shop", "question": QUESTION}, context=_context())

    assert sorted(request.query for request in requests) == sorted([*first_queries, "order totals"])
    assert output["result"]["rows"] == [[10.0], [25.5]]
