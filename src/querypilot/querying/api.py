"""自然语言单图的完整操作和框架集成入口。"""

from querypilot.runtime.api import Settings
from querypilot.sql_generation.api import PROMPT_VERSION, SqlGenerator, generate_sql
from ._retrieval_tool import SEARCH_KNOWLEDGE_TOOL_NAME, build_retrieval_tool
from .models import (
    AgentLimitError, RETRYABLE_SEARCH_ERRORS, QueryInput, QueryOutput, QueryState, QueryContext, SearchOutcome,
)
from ._context import TableContext, assemble_context
from ._render import SCHEMA_RENDER_VERSION, StructureFormat, render_context
from ._serving import start_serving
from ._single_graph import (
    AGENT_MODEL_NODE, GRAPH_VERSION, KNOWLEDGE_SOURCES, RETRIEVAL_CALL_LIMIT, RETRIEVAL_TOP_K,
    ContextSource, build_query_graph,
    query_result_row_count,
)


def ask(database_id: str, question: str, settings: Settings, *, generator: SqlGenerator = generate_sql,
        run_context=None) -> QueryOutput:
    """完成一次原单图查询。

    参数：已登记源、问题、配置，可注入四参生成器及已有上下文。
    返回：原 sql/result 输出；模型/登记/SQL 安全错误原样传播。
    副作用：模型生成和只读 SQLite；不检索、不修复、不创建额外 Agent。
    """
    from querypilot.runtime.api import task_run

    owned = run_context is None
    with task_run("query", settings, run_context=run_context, command="ask", private=True,
                  config={"graph_version": GRAPH_VERSION, "prompt_version": PROMPT_VERSION,
                          "max_rows": settings.max_rows, "query_timeout_ms": settings.query_timeout_ms,
                          "max_response_bytes": settings.max_response_bytes}) as context:
        graph = build_query_graph(settings, generator=generator, run_context=context)
        logs = context.graph_middleware(row_count=query_result_row_count)
        result = graph.invoke({"database_id": database_id, "question": question},
                              config=logs.config(run_id=context.run_id, database_id=database_id))
        if owned:
            context.complete(result)
        return result


__all__ = [
    "ask", "build_query_graph", "build_retrieval_tool", "start_serving", "GRAPH_VERSION", "ContextSource", "TableContext",
    "assemble_context", "render_context", "StructureFormat", "SCHEMA_RENDER_VERSION", "QueryInput", "QueryOutput",
    "QueryState", "SqlGenerator", "query_result_row_count", "QueryContext", "RETRIEVAL_TOP_K", "KNOWLEDGE_SOURCES",
    "SearchOutcome", "RETRYABLE_SEARCH_ERRORS", "AgentLimitError", "RETRIEVAL_CALL_LIMIT", "AGENT_MODEL_NODE",
    "SEARCH_KNOWLEDGE_TOOL_NAME",
]
