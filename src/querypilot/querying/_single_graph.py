"""要求显式指定数据库的 Text2SQL 工作流。

此图复用 Phase 0 的模型适配器、AST 校验器和只读执行器。走哪条路径在编译时由 context_source 选定：
schema、ddl、knowledge、retrieval 是线性的，没有条件边；agentic 里模型和检索 tool 之间有一个循环。
目前不含选库、SQL 修复、checkpoint 或长期记忆。
"""

from collections.abc import Callable
from dataclasses import asdict
from functools import partial
from typing import Any, Literal, NoReturn

import langsmith
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime
from langgraph.types import RetryPolicy, Send

from querypilot.databases.api import execute_sql, format_schema, get_schema, get_table_ddl, validate_sql
from querypilot.retrieval.api import (
    KnowledgeRetrievalError, KnowledgeScope, RetrievalHit, RetrievalMethod, RetrievalRequest, RetrievalResult,
    load_scope_chunks, load_table_chunks, retrieve_knowledge,
)
from querypilot.runtime.api import Settings
from querypilot.sql_generation.api import (
    AGENT_SYSTEM_PROMPT, SqlGenerator, build_chat_model, generate_sql, is_retryable_model_error,
    strip_sql_fence, total_chat_tokens,
)

from ._context import (
    RETRIEVAL_TOP_K, assemble_context, expand_to_documents, retrieve_hits, retrieve_with_table_chunks,
    table_chunks_of,
)
from ._render import StructureFormat, render_context
from ._retrieval_tool import build_retrieval_tool, invalid_call_to_tool_message
from .models import AgentLimitError, QueryContext, QueryInput, QueryOutput, QueryState, SearchOutcome

GRAPH_VERSION = "single-v3"
"""查询图的实现版本，写进运行配置和评测报告；图的路径或节点职责变了就升版本。"""

ContextSource = Literal["schema", "ddl", "knowledge", "retrieval", "agentic"]
"""模型收到的 Schema 来源，编译图时选定；取值含义见 build_query_graph。"""

KNOWLEDGE_SOURCES: tuple[ContextSource, ...] = ("knowledge", "retrieval", "agentic")
"""读知识库的来源：调用图时要在运行时 context 里给出 Knowledge Scope，评测要给检索题集。"""

RETRIEVAL_CALL_LIMIT = 5
"""自主检索中一次请求允许的检索工具调用总数。"""

AGENT_MODEL_NODE = "agent"
"""自主检索图中调用模型的节点名。"""


def route_after_agent(state: QueryState) -> Literal["tools", "take_sql", "fail_retrieval_limit"]:
    """agentic 来源里模型回复之后去哪。参数损坏的调用和合法调用各占一次额度。

    参数:
        state: 图状态；messages 的最后一条是模型刚给出的回复（AIMessage）。
    返回:
        "take_sql"：没有 tool 调用，把回复正文当作 SQL。
        "fail_retrieval_limit"：本批有 tool 调用，执行后总数会超出上限。
        "tools"：本批有 tool 调用且在上限内，去执行检索。
    """
    messages = state["messages"]
    reply = messages[-1]
    batch_size = len(reply.tool_calls) + len(reply.invalid_tool_calls)
    if not batch_size:
        return "take_sql"
    used_calls = sum(isinstance(message, ToolMessage) for message in messages)
    if used_calls + batch_size > RETRIEVAL_CALL_LIMIT:
        return "fail_retrieval_limit"
    return "tools"


def route_after_tools(state: QueryState) -> Literal["agent"] | Send:
    """读取本批 ToolMessage 的 artifact，决定返回 agent 或进入检索失败出口。

    有不可重试的失败时，返回 Send("fail_retrieval", (error_type, reason))，
    把本批第一个这样的结果的类别和原因交给失败节点。否则返回 "agent"。
    """
    messages = state["messages"]
    tool_messages = []
    for i in range(len(messages) - 1, -1, -1):
        if not isinstance(messages[i], ToolMessage):
            break
        tool_messages.append(messages[i])
    for i in range(len(tool_messages) - 1, -1, -1):
        message = tool_messages[i]
        if isinstance(message.artifact, SearchOutcome):
            error_type = message.artifact.error_type
            retryable = message.artifact.retryable
            reason = message.artifact.reason
            if error_type and not retryable:
                return Send("fail_retrieval", (error_type, reason))
            continue
    return "agent"


def query_result_row_count(output: Any) -> int | None:
    """从 QueryPilot 输出中只提取安全的行数。

    参数:
        output: 节点增量或图最终输出，也可能不是字典。
    返回:
        result.row_count 为非负整数时返回该值，否则返回 None。
        不修改 output，不返回 SQL、列名或结果行。
    """
    result = output.get("result") if isinstance(output, dict) else None
    count = result.get("row_count") if isinstance(result, dict) else None
    return count if type(count) is int and count >= 0 else None


def build_query_graph(
    settings: Settings,
    *,
    generator: SqlGenerator = generate_sql,
    run_context=None,
    context_source: ContextSource = "schema",
    knowledge_reader: Callable[[KnowledgeScope], list[RetrievalHit]] = load_scope_chunks,
    structure_format: StructureFormat = "columns",
    retriever: Callable[[RetrievalRequest], RetrievalResult] = retrieve_knowledge,
    table_chunk_reader: Callable[[KnowledgeScope, list[str]], dict[str, str]] = load_table_chunks,
    method: RetrievalMethod = "hybrid",
    rerank: bool = True,
    small_to_big: bool = False,
    chat_model: BaseChatModel | None = None,
) -> CompiledStateGraph:
    """编译从问题生成 SQL、校验并只读执行的查询图。

    参数:
        settings: 数据目录、模型连接信息及 SQL 执行上限。
        generator: SQL 生成函数，返回 GeneratedSql；默认调用真实模型，测试可注入固定结果。
        run_context: 传给只读执行器的运行上下文；为 None 时每次执行各自开一次运行记录。
        context_source: 模型收到的 Schema 来源，编译时选定。"schema" 为每张表的表名和列名，
            "ddl" 为每张表的 CREATE TABLE 原文，"knowledge" 为这个库的全部知识经组装和渲染的文本，
            "retrieval" 为用问题原文检索一次、只含被命中的表的文本。"agentic" 为模型自己调用检索 tool
            （零次或多次）后交出 SQL：模型开始时只看到问题和 agent-v1 系统提示，不用 generator。
        knowledge_reader: knowledge 来源读出一个 Knowledge Scope 下全部 Chunk 的函数；默认读知识库，
            测试可注入固定结果。其他来源不调用。
        structure_format: knowledge 和 retrieval 来源里表结构的写法，见 StructureFormat；其他来源忽略。
        retriever: retrieval 来源和 agentic 来源检索 tool 的检索函数，收一个 RetrievalRequest、返回 RetrievalResult；默认
            retrieve_knowledge（每次按配置新建 Embedder 和 Reranker），评测可传入共用客户端的版本。
        table_chunk_reader: retrieval 来源和检索 tool 按表名读表 Chunk 的函数，参数为 (Scope, 表名列表)。
        method, rerank: retrieval 来源的检索方法和是否重排，默认 hybrid + 重排；top_k 固定为 RETRIEVAL_TOP_K。
        small_to_big: 只用于 retrieval 来源。打开时照常检索一次，选出的表不变，但每张被命中的表以完整的
            Document（表、全部列、出向的全部关系）交给模型，内容由 knowledge_reader 读出，与 knowledge 来源里
            这张表的渲染逐字相同；表的先后仍按检索名次。此时不调用 table_chunk_reader。默认关闭。
        chat_model: agentic 来源绑定检索 tool 的聊天模型；为 None 时按 settings 构建真实模型，测试可注入
            按脚本回复的假模型。其他来源不使用。agentic 的检索固定为 hybrid + 重排，不看 method、rerank，
            结构写法固定为 columns。
    返回:
        可调用的已编译 LangGraph；输入为 QueryInput，输出为 QueryOutput。knowledge、retrieval 和 agentic
        来源调用时要传 context=QueryContext(knowledge_scopes=...)，其他来源不需要。
    异常:
        ValueError: context_source 不是上面列出的取值，或在 retrieval 以外的来源上打开 small_to_big。
    说明:
        凭据和数据库路径留在节点闭包内，不写入图状态；Knowledge Scope 只经运行时 context 传入，
        也不写入图状态。编译时关闭本进程的 LangSmith 追踪，见下面的注释。
    """
    # LangGraph 每次运行都会按 LANGCHAIN_TRACING_V2 等环境变量决定是否把每个节点的输入、状态和输出上传到
    # LangSmith，其中有问题原文、Schema、Hit 正文、SQL 和结果行；这些不能发到外部服务。这里用 langsmith
    # 的全局开关关掉追踪：它优先于环境变量，对之后的所有线程都有效。
    langsmith.configure(enabled=False)
    def load_columns(state: QueryState) -> dict[str, Any]:
        """读取已登记数据库每张表的表名和列名。

        参数:
            state: 至少包含 database_id 的图状态。
        返回:
            状态增量：schema 为 format_schema 的文本，allowed_tables 为表名列表。
        异常:
            RegistryError: database_id 未登记或登记路径无效。
        """
        schema = get_schema(state["database_id"], settings)
        return {"schema": format_schema(schema), "allowed_tables": list(schema)}

    def load_ddl(state: QueryState) -> dict[str, Any]:
        """读取已登记数据库每张用户表的建表语句。

        参数:
            state: 至少包含 database_id 的图状态。
        返回:
            状态增量：schema 为按表名排序、以空行分隔的 CREATE TABLE 原文，
            allowed_tables 为表名列表（不含 sqlite_ 内部表），table_ddl 为表名 → CREATE TABLE 原文。
        异常:
            RegistryError: database_id 未登记或登记路径无效。
        """
        table_ddl = get_table_ddl(state["database_id"], settings)
        return {"schema": "\n\n".join(table_ddl.values()), "allowed_tables": list(table_ddl), "table_ddl": table_ddl}

    def load_knowledge(state: QueryState, runtime: Runtime[QueryContext]) -> dict[str, Any]:
        """按运行时 context 里当前库的 Knowledge Scope 读出全部 Chunk。

        参数:
            state: 至少包含 database_id 的图状态。
            runtime: context 为 QueryContext，提供"database_id → Knowledge Scope"对照表。
        返回:
            状态增量：hits 为全部 Chunk（当作 Hit），table_chunks 为其中表 Chunk 的表名 → 正文。
            Scope 本身不写入状态。
        异常:
            KeyError: 对照表里没有当前库；此时不读知识、不调用模型。
            KnowledgeRetrievalError: 读取失败，类别沿用读取层。
        """
        read_scope = runtime.context.knowledge_scopes[state["database_id"]]
        hits = knowledge_reader(read_scope)
        return {"hits": hits, "table_chunks": table_chunks_of(hits)}

    def retrieve(state: QueryState, runtime: Runtime[QueryContext]) -> dict[str, Any]:
        """用问题原文在当前库的 Knowledge Scope 里检索一次，再读出 Hit 所属各表的表 Chunk。

        参数:
            state: 含 database_id 和 question 的图状态。
            runtime: context 为 QueryContext，提供"database_id → Knowledge Scope"对照表。
        返回:
            状态增量：hits 为检索命中的 Hit，table_chunks 为它们所属各表的表名 → 表 Chunk 正文。
            打开 small_to_big 时，hits 换成这些表的全部 Chunk（见 expand_to_documents），表 Chunk 取自其中，
            所属的表与检索命中的表相同。Scope 本身不写入状态。
        异常:
            KeyError: 对照表里没有当前库；此时不检索、不调用模型。
            KnowledgeRetrievalError: 没有命中（no_match），命中的表缺表 Chunk（knowledge_state_error），
                或检索失败（input_error、embedding_error、rerank_error 及读取层的类别）。都让请求失败，
                不退回其他来源。
        """
        scope = runtime.context.knowledge_scopes[state["database_id"]]
        request = RetrievalRequest(query=state["question"], scope=scope, method=method, rerank=rerank,
                                   top_k=RETRIEVAL_TOP_K)
        if small_to_big:
            hits = expand_to_documents(retrieve_hits(retriever, request), knowledge_reader(scope))
            return {"hits": hits, "table_chunks": table_chunks_of(hits)}
        hits, table_chunks = retrieve_with_table_chunks(retriever, table_chunk_reader, request)
        return {"hits": hits, "table_chunks": table_chunks}

    def build_context(state: QueryState) -> dict[str, str]:
        """把 Hit 组装成 Retrieval Context，按编译时的结构写法渲染成给模型的 Schema。

        参数:
            state: 含 hits、table_chunks 和 load_schema 产出的 table_ddl 的图状态。
        返回:
            状态增量：schema 为渲染后的文本，替换 load_schema 写的那份。
        """
        table_context = assemble_context(state["hits"], state["table_chunks"])
        return {"schema": render_context(table_context, structure_format=structure_format,
                                         table_ddl=state["table_ddl"])}

    def generate(state: QueryState) -> dict[str, Any]:
        """根据问题和 Schema 生成候选 SQL，不注入 oracle evidence。

        参数:
            state: 含 question 和 load_schema 产出的 schema 的图状态。
        返回:
            状态增量：generated_sql 候选语句，以及模型接口报告的 prompt_tokens 和
            completion_tokens（接口没有返回用量时为 None）。
        异常:
            模型调用失败时向上抛出适配器异常，固定检索由图节点处理可重试错误。
        """
        generated = generator(state["question"], state["schema"], "", settings)
        return {"generated_sql": generated.sql, "prompt_tokens": generated.prompt_tokens,
                "completion_tokens": generated.completion_tokens}

    def validate(state: QueryState) -> dict[str, str]:
        """校验候选 SQL 的 AST 并施加行数上限。

        参数:
            state: 含 generated_sql 和 allowed_tables 的图状态。
        返回:
            含 sql 字段的状态增量；该字段是允许执行的受限 SQL。
        异常:
            SqlRejected: 语句不是受允许的单条只读查询。
        """
        return {"sql": validate_sql(state["generated_sql"], set(state["allowed_tables"]), settings.max_rows)}

    def execute(state: QueryState) -> dict[str, dict[str, Any]]:
        """使用 Phase 0 只读执行器运行通过校验的 SQL。

        参数:
            state: 含 database_id 和校验后 sql 的图状态。
        返回:
            含 result 的状态增量；result 包含 SQL、列、行数和耗时。
        异常:
            QueryLimitError: 查询超时或响应超限。
            sqlite3.DatabaseError: SQLite 无法执行该查询。
        """
        result = execute_sql(state["database_id"], state["sql"], settings, run_context=run_context)
        return {"result": asdict(result)}

    def start_agent(state: QueryState) -> dict[str, Any]:
        """agentic 的第一步：得出允许的表，并用问题开始对话。表名列名只给 AST 检查用，不交给模型。

        参数:
            state: 含 database_id 和 question 的图状态。
        返回:
            状态增量：allowed_tables 为这个库的全部表名，messages 为只含问题的一条消息。
        异常:
            RegistryError: database_id 未登记或登记路径无效。
        """
        return {"allowed_tables": list(get_schema(state["database_id"], settings)),
                "messages": [HumanMessage(state["question"])]}

    def call_model(state: QueryState) -> dict[str, Any]:
        """把系统提示和到目前为止的对话交给绑定了检索 tool 的模型，追加它的回复。

        异常:
            模型调用失败时向上抛出客户端异常，由节点的重试策略决定是否重试。
        """
        return {"messages": [agent_model.invoke([SystemMessage(AGENT_SYSTEM_PROMPT), *state["messages"]])]}

    def handle_retrieval_calls(state: QueryState, config: RunnableConfig) -> dict[str, list[ToolMessage]]:
        """ToolNode 只执行已解析的调用，参数损坏的调用也各自追加一条反馈。"""
        reply = state["messages"][-1]
        errors = [invalid_call_to_tool_message(call) for call in reply.invalid_tool_calls]
        results = tool_node.invoke(state, config=config)["messages"] if reply.tool_calls else []
        return {"messages": [*results, *errors]}

    def fail_retrieval(failure: tuple[str, str]) -> NoReturn:
        """抛出路由选中的检索失败，沿用工具给出的类别和原因。"""
        error_type, reason = failure
        raise KnowledgeRetrievalError(error_type, reason)

    def fail_retrieval_limit(state: QueryState) -> NoReturn:
        """超限时结束请求并报告检索次数超出上限。"""
        raise AgentLimitError("retrieval_limit")

    def take_sql(state: QueryState) -> dict[str, Any]:
        """去掉最终回复的 SQL 围栏，并汇总每次模型回复的 token 用量。"""
        messages = state["messages"]
        model_replies = [message for message in messages if isinstance(message, AIMessage)]
        prompt_tokens, completion_tokens = total_chat_tokens(model_replies)
        return {
            "generated_sql": strip_sql_fence(messages[-1].text),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }

    # 每种来源在 generate_sql 之前的节点；之后的三个节点所有来源相同。
    prefix = {
        "schema": [("load_schema", load_columns)],
        "ddl": [("load_schema", load_ddl)],
        "knowledge": [("load_schema", load_ddl), ("load_knowledge", load_knowledge), ("build_context", build_context)],
        "retrieval": [("load_schema", load_ddl), ("retrieve", retrieve), ("build_context", build_context)],
    }
    if context_source not in (*prefix, "agentic"):
        raise ValueError(f"unknown context_source {context_source!r}; expected one of {sorted((*prefix, 'agentic'))}")
    if small_to_big and context_source != "retrieval":
        raise ValueError(f"small_to_big only applies to context_source 'retrieval', got {context_source!r}")
    builder = StateGraph(QueryState, input_schema=QueryInput, output_schema=QueryOutput, context_schema=QueryContext)
    # 固定检索和自主检索由 LangGraph 重试模型节点，默认客户端关闭 SDK 重试，避免叠加。
    # 可恢复的模型异常由 sql_generation 模块判定。
    model_node_retry_policy = RetryPolicy(
        max_attempts=3, initial_interval=1.0, backoff_factor=2.0,
        jitter=True, retry_on=is_retryable_model_error,
    )
    if context_source == "agentic":
        search_tool = build_retrieval_tool(retriever=retriever, table_chunk_reader=table_chunk_reader)
        tool_node = ToolNode([search_tool])
        agent_model = (chat_model if chat_model is not None else build_chat_model(settings)).bind_tools([search_tool])
        builder.add_node("load_schema", start_agent)
        builder.add_node(AGENT_MODEL_NODE, call_model, retry_policy=model_node_retry_policy)
        builder.add_node("tools", handle_retrieval_calls)
        builder.add_node("fail_retrieval", fail_retrieval)
        builder.add_node("fail_retrieval_limit", fail_retrieval_limit)
        builder.add_conditional_edges(AGENT_MODEL_NODE, route_after_agent, ["tools", "take_sql", "fail_retrieval_limit"])
        builder.add_conditional_edges("tools", route_after_tools, [AGENT_MODEL_NODE, "fail_retrieval"])
        builder.add_edge("load_schema", AGENT_MODEL_NODE)
        builder.add_sequence([("take_sql", take_sql), ("validate_sql", validate), ("execute_sql", execute)])
    else:
        # 仅固定检索的默认客户端交由图层重试，注入的生成器仍按四参数调用。
        if context_source == "retrieval" and generator is generate_sql:
            generator = partial(generate_sql, max_retries=0)
        nodes = prefix[context_source]
        builder.add_sequence(nodes)
        builder.add_node(
            "generate_sql", generate,
            retry_policy=model_node_retry_policy if context_source == "retrieval" else None,
        )
        builder.add_sequence([
            ("validate_sql", validate),
            ("execute_sql", execute),
        ])
        builder.add_edge(nodes[-1][0], "generate_sql")
        builder.add_edge("generate_sql", "validate_sql")
    builder.add_edge(START, "load_schema")
    builder.add_edge("execute_sql", END)
    return builder.compile(name="querypilot_single")
