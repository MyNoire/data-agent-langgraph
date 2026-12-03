"""用户端只凭 reader 连接串，经检索 tool 在专用测试库上检索成功。Embedding 和重排用假实现，不联网。

ToolNode 在这里直接充当调用方；agentic 查询图里的调用见 test_graph_agentic_source.py。
"""

from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

from querypilot.knowledge.api import KnowledgeReadSettings
from querypilot.querying.api import QueryContext, build_retrieval_tool
from querypilot.retrieval.api import load_table_chunks, retrieve_knowledge
from _rerank_fakes import FakeReranker
from test_knowledge_retrieval import VECTOR_QUERY, retrieval_source, vector_source  # noqa: F401  夹具按名字注入


class _AgentState(TypedDict):
    """调用方的运行状态：当前库和对话消息。"""

    database_id: str
    messages: Annotated[list, add_messages]


def test_the_tool_retrieves_with_only_the_reader_connection_string(vector_source):
    """输入：测试库里有一份带假向量的 Corpus；只读配置里只有 reader 连接串（没有 admin、importer）；
    模型只给查询。

    输出：tool 正常返回——命中的表名、固定说明，以及 items 表的知识；不是失败文本。
    """
    storage, _, scope, embedder = vector_source
    reader_only = KnowledgeReadSettings(_env_file=None, read_dsn=storage.read_dsn)
    reranker = FakeReranker()
    tool = build_retrieval_tool(
        retriever=lambda request: retrieve_knowledge(request, reader_only, embedder, reranker),
        table_chunk_reader=lambda tool_scope, tables: load_table_chunks(tool_scope, tables, reader_only),
    )
    builder = StateGraph(_AgentState, context_schema=QueryContext)
    builder.add_node("tools", ToolNode([tool]))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    call = AIMessage(content="", tool_calls=[{"name": tool.name, "args": {"query": VECTOR_QUERY}, "id": "call-1"}])

    output = builder.compile().invoke({"database_id": scope.database_id, "messages": [call]},
                                      context=QueryContext(knowledge_scopes={scope.database_id: scope}))
    message = output["messages"][-1]

    assert message.status != "error"
    assert "类别: " not in message.content
    assert message.content.startswith('命中的表: "items"')
    assert "以下是与查询最相关的候选知识，不保证足以回答问题。" in message.content
    assert '表 "items"' in message.content
    assert reranker.calls and embedder.query_calls == 1
