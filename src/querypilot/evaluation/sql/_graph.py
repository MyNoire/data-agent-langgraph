"""逐题运行单图的 Text2SQL 评测；与 direct-prompt baseline 分开保存。"""

from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
import json
import threading
import time
from pathlib import Path
from typing import cast

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, ToolMessage
from pydantic import ValidationError

from querypilot.runtime.api import Settings
from querypilot.databases.api import execute_sql
from querypilot.sql_generation.api import AGENT_PROMPT_VERSION, PROMPT_VERSION, generate_sql, total_chat_tokens
from ._cases import mark_legacy_frozen_cases
from ._compare import content_match, strict_execution_match
from ._results import (
    CaseRecord, EvalReport, build_report, finish_case_record, new_case_record, summarize_repeats, summarize_retrieval_trace,
)
from querypilot.querying.api import (
    AGENT_MODEL_NODE, GRAPH_VERSION, SEARCH_KNOWLEDGE_TOOL_NAME, ContextSource, QueryContext, SearchOutcome,
    SqlGenerator, StructureFormat, build_query_graph, query_result_row_count,
)
from querypilot.retrieval.api import (
    KnowledgeScope, RetrievalHit, RetrievalMethod, RetrievalRequest, RetrievalResult, hit_table,
    load_scope_chunks, load_table_chunks, retrieve_knowledge,
)
from .models import ModelFailure, SearchRecord


class _ModelAttempts(BaseCallbackHandler):
    """每题独享一个观察器。模型节点成功返回后，下一次进入才算新的调用。"""

    def __init__(self, node: str) -> None:
        self.node = node
        self.calls = 0
        self.retries = 0
        self.failures: list[ModelFailure] = []
        self._attempt = 0
        self._run_id = None

    def on_chain_start(self, serialized, inputs, *, run_id, name=None, metadata=None, **kwargs) -> None:
        if name != self.node or (metadata or {}).get("langgraph_node") != self.node:
            return
        self._run_id = run_id
        if self._attempt == 0:
            self.calls += 1
        else:
            self.retries += 1
        self._attempt += 1

    def on_chain_end(self, outputs, *, run_id, **kwargs) -> None:
        if run_id == self._run_id:
            self._attempt = 0
            self._run_id = None

    def on_chain_error(self, error, *, run_id, **kwargs) -> None:
        if run_id != self._run_id:
            return
        failure: ModelFailure = {
            "node": self.node, "model_call": self.calls, "attempt": self._attempt,
            "error_type": type(error).__name__,
        }
        # 部分客户端只在 response 上保留 HTTP 元数据，不读取响应正文。
        response = getattr(error, "response", None)
        status = getattr(error, "status_code", None) or getattr(response, "status_code", None)
        if type(status) is int:
            failure["http_status"] = status
        code = getattr(error, "code", None)
        if isinstance(code, str) or type(code) is int:
            failure["error_code"] = str(code)
        request_id = getattr(error, "request_id", None) or getattr(response, "headers", {}).get("x-request-id")
        if isinstance(request_id, str):
            failure["request_id"] = request_id
        self.failures.append(failure)

    @property
    def failed(self) -> bool:
        """每次重试对应一次先前的失败。多出的一次失败表示模型最终没有恢复。"""
        return len(self.failures) > self.retries


@dataclass
class _CaseRun:
    """一道题在工作线程里跑出来的原始结果，交给主线程比对和记录。

    token_usage 是模型调用的两项用量。result 和 gold_rows 分别是图的执行结果和金标准结果行。
    题内出错时保留异常以及出错之前已经拿到的数据。started 和 finished 是工作线程里的起止时刻。
    hit_tables 是固定检索命中的表。自主检索另保存私有轨迹 searches 和模型调用次数。
    """

    started: float
    finished: float = 0.0
    predicted_sql: str | None = None
    token_usage: tuple[int | None, int | None] | None = None
    result: dict | None = None
    gold_rows: list | None = None
    error: Exception | None = None
    hit_tables: set[str] | None = None
    searches: list[SearchRecord] | None = None
    model: _ModelAttempts | None = None


class _ToolResults(BaseCallbackHandler):
    """保留工具已返回的结果，以便工具节点因同批异常而无法写入状态时使用。"""

    def __init__(self) -> None:
        self.by_call: dict[str, ToolMessage | str] = {}

    def on_tool_end(self, output, **kwargs) -> None:
        if isinstance(output, ToolMessage) and output.name == SEARCH_KNOWLEDGE_TOOL_NAME:
            self.by_call[output.tool_call_id] = output

    def on_tool_error(self, error, *, tool_call_id=None, **kwargs) -> None:
        if tool_call_id is not None:
            self.by_call[tool_call_id] = "input_error" if isinstance(error, ValidationError) else type(error).__name__


def _search_record(query: str | None, outcome: ToolMessage | str) -> SearchRecord:
    """从工具消息的结构化结果或回调的异常类别构造私有逐次记录。"""
    if isinstance(outcome, str):
        return {"query": query, "error_type": outcome}
    artifact = outcome.artifact
    if not isinstance(artifact, SearchOutcome):
        return {"query": query, "error_type": "input_error"}
    if artifact.error_type is not None:
        return {"query": query, "error_type": artifact.error_type}
    return {"query": query, "tables": list(artifact.tables)}


def _read_search_messages(messages: list[AnyMessage], queries: dict[str, str | None], searches: list[SearchRecord],
                          replies: list[AIMessage], tool_results: _ToolResults) -> None:
    """按调用 ID 配对模型发出的查询和工具返回的结果，保留工具消息的顺序。"""
    for message in messages:
        if isinstance(message, AIMessage):
            replies.append(message)
            for call in message.tool_calls:
                query = call["args"].get("query")
                if call["name"] == SEARCH_KNOWLEDGE_TOOL_NAME and call["id"] is not None:
                    queries[call["id"]] = query if isinstance(query, str) else None
        elif isinstance(message, ToolMessage) and message.name == SEARCH_KNOWLEDGE_TOOL_NAME:
            searches.append(_search_record(queries.pop(message.tool_call_id, None), message))
            tool_results.by_call.pop(message.tool_call_id, None)


def _run_case(graph, config, query_context: QueryContext, case: dict, settings: Settings, run_context,
              *, context_source: ContextSource) -> _CaseRun:
    """在工作线程里跑一道题：先走查询图，再执行金标准 SQL。题内的错误记在返回值里，不抛出。"""
    agentic = context_source == "agentic"
    run = _CaseRun(started=time.monotonic(), searches=[] if agentic else None)
    database_id = case["db_id"]
    queries: dict[str, str | None] = {}
    replies: list[AIMessage] = []
    tool_results = _ToolResults()
    if context_source in ("retrieval", "agentic"):
        run.model = _ModelAttempts(AGENT_MODEL_NODE if agentic else "generate_sql")
        config = {**config, "callbacks": [*config["callbacks"], run.model]}
        if agentic:
            config["callbacks"].append(tool_results)
    try:
        answer: dict[str, object] = {}
        for part in graph.stream({"database_id": database_id, "question": case["question"]}, config=config,
                                 context=query_context, stream_mode="updates", version="v2"):
            if part["type"] != "updates":
                continue
            for delta in part["data"].values():
                if not isinstance(delta, dict):
                    continue
                if run.searches is not None and "messages" in delta:
                    _read_search_messages(delta["messages"], queries, run.searches, replies, tool_results)
                if "hits" in delta:
                    run.hit_tables = {hit_table(hit) for hit in delta["hits"]}
                if "generated_sql" in delta:
                    run.predicted_sql = delta["generated_sql"]
                    run.token_usage = (delta["prompt_tokens"], delta["completion_tokens"])
                if "sql" in delta:
                    answer["sql"] = delta["sql"]
                if "result" in delta:
                    answer["result"] = delta["result"]
        if set(answer) != {"sql", "result"}:
            raise RuntimeError("graph stream ended without a complete answer")
        run.result = answer["result"]
        run.gold_rows = execute_sql(database_id, case["SQL"], settings, run_context=run_context).rows
    except Exception as exc:
        run.error = exc
        if run.searches is not None:
            for call_id, query in queries.items():
                outcome = tool_results.by_call.get(call_id)
                if outcome is not None:
                    run.searches.append(_search_record(query, outcome))
    if agentic and run.token_usage is None and run.model and run.model.calls:
        # 有模型调用没有返回回复时，这一题的完整用量未知。
        run.token_usage = total_chat_tokens(replies) if len(replies) == run.model.calls else (None, None)
    run.finished = time.monotonic()
    return run


def _case_record(position: int, case: dict, run: _CaseRun, graph_run_id: str,
                 relevant_tables: list[str] | None = None) -> CaseRecord:
    """把一道题跑出来的原始结果比对、定类，写成逐题记录；在主线程里调用。

    图执行成功就算有效 SQL；之后金标准 SQL 出错的题仍记为 error，但保留已经拿到的预测、行数和用量。
    固定检索按一次命中的表判断是否拿全。自主检索按逐次检索命中的并集判断，并记录首次拿全的时机。
    """
    record = new_case_record(position, case, evidence_used=False, graph_run_id=graph_run_id)
    if run.model is not None:
        record["model_calls"] = run.model.calls
        record["model_retries"] = run.model.retries
        record["model_failures"] = run.model.failures
    if run.searches is not None:
        tables: set[str] = set()
        required = set(relevant_tables or [])
        complete_at = None
        for index, search in enumerate(run.searches, start=1):
            tables.update(search.get("tables", []))
            if required <= tables:
                complete_at = index
                break
        record["searches"] = run.searches
        record["search_count"] = len(run.searches)
        record["tables_complete"] = complete_at is not None
        record["complete_at_search"] = complete_at
    elif relevant_tables is not None:
        record["tables_complete"] = run.hit_tables is not None and set(relevant_tables) <= run.hit_tables
    if run.predicted_sql is not None:
        record["predicted_sql"] = run.predicted_sql
    if run.token_usage is not None:
        record["prompt_tokens"], record["completion_tokens"] = run.token_usage
    if run.result is not None:
        record["valid_sql"] = True
        record["row_count"] = run.result["row_count"]
    if run.error is not None:
        # 带类别的错误（检索、知识读取）记类别，否则记异常类名。
        record["error_type"] = getattr(run.error, "error_type", None) or type(run.error).__name__
        # 模型异常文本可能包含完整响应，失败详情只从 model_failures 读取。
        if run.model is not None and run.model.failed:
            record["error"] = type(run.error).__name__
        else:
            record["error"] = f"{type(run.error).__name__}: {run.error}"
    else:
        record["execution_match"] = strict_execution_match(run.result["rows"], run.gold_rows)
        record["content_match"] = content_match(run.result["rows"], run.gold_rows)
    return finish_case_record(record, run.started, finished=run.finished)


def _split(records: list[CaseRecord]) -> dict:
    """一组记录按 tables_complete 分成拿全 / 没拿全，各给题数，以及严格执行匹配（matched、rate）和内容匹配
    （content_matched、content_rate）的题数和比例；没有题时比例为 None。"""
    split = {}
    for name, complete in (("complete", True), ("incomplete", False)):
        group = [record for record in records if record["tables_complete"] is complete]
        matched = sum(record["execution_match"] for record in group)
        content_matched = sum(record["content_match"] for record in group)
        split[name] = {"cases": len(group), "matched": matched, "rate": matched / len(group) if group else None,
                       "content_matched": content_matched,
                       "content_rate": content_matched / len(group) if group else None}
    return split


def _tables_complete_summary(records: list[CaseRecord]) -> dict:
    """retrieval 来源的"表是否拿全"汇总：整体一份，每个库一份（按库在题集里第一次出现的顺序）。"""
    databases = list(dict.fromkeys(record["database_id"] for record in records))
    return {"overall": _split(records),
            "by_database": {database: _split([r for r in records if r["database_id"] == database])
                            for database in databases}}


def run_graph(cases_path: Path, settings: Settings, *, generator: SqlGenerator = generate_sql,
              chat_model: BaseChatModel | None = None,
              workers: int = 1, repeats: int = 1, context_source: ContextSource = "schema",
              structure_format: StructureFormat = "columns",
              knowledge_scopes: dict[str, KnowledgeScope] | None = None,
              knowledge_reader: Callable[[KnowledgeScope], list[RetrievalHit]] = load_scope_chunks,
              method: RetrievalMethod = "hybrid", rerank: bool = True, small_to_big: bool = False,
              retriever: Callable[[RetrievalRequest], RetrievalResult] = retrieve_knowledge,
              table_chunk_reader: Callable[[KnowledgeScope, list[str]], dict[str, str]] = load_table_chunks,
              relevant_tables: dict[int, list[str]] | None = None,
              run_context) -> EvalReport:
    """对一份题集逐题运行查询图并计分，返回报告。

    参数：
        cases_path：题集文件，JSON 列表，每题含 db_id、question 和金标准 SQL。
        settings：数据目录、模型和 SQL 执行上限。
        generator：SQL 生成函数；测试可注入固定结果。workers 大于 1 时会被多个线程同时调用。
        chat_model：自主检索使用的聊天模型，可注入脚本化假模型。
        repeats：重复执行题集的遍数，每遍完成后才开始下一遍。
        workers：同时在跑的题数，默认 1。工作线程里只跑查询图和金标准 SQL；结果比对、逐题记录
            和进度事件都在调用方的线程里。每题的 latency_ms 从这道题开始跑图量到金标准 SQL 执行完，
            不含排队和结果比对；大于 1 时会被同时进行的请求拉高，耗时只在线程数相同的运行之间比较。
        context_source：编译查询图时选的 Schema 来源，默认 schema；记进报告。
        structure_format：knowledge 来源里表结构的写法，编译查询图时传入。
        knowledge_scopes：每题调用查询图时作为运行时 context 传入的"db_id → Knowledge Scope"对照表。
        knowledge_reader：knowledge 来源读出一个 Scope 全部 Chunk 的函数，默认读知识库；retrieval 来源打开
            small_to_big 时也用它取命中表的完整 Document。
        method、rerank、retriever、table_chunk_reader：retrieval 来源的检索配置、检索函数和表 Chunk 读取
            函数，编译查询图时传入；small_to_big 同样在编译时传入（见 build_query_graph）。批量运行应传入共用客户端的检索函数（api.run_graph 传 shared_retriever）。
        relevant_tables：retrieval 和 agentic 来源下题号 → Relevant Set 的表，有题缺了时在开始前报 ValueError。
        run_context：外层运行上下文，事件和 SQL 审计都写进它；由调用方发布结果和关闭。
    返回：
        EvalReport。records 先按遍次再按题集顺序排列，与哪题先跑完无关。
    异常：
        题内的错误（模型失败、SQL 被拒、执行出错）记在那一题上，继续下一题。
        只有调用方的线程提交题目，处理完一道才提交下一道；所以它带着异常离开之后（它自己出错、
        Ctrl+C）不会再有新题开始，已经在跑的题（最多 workers 道）跑完后结果丢弃。
    副作用：
        每题提交时写 eval_case_started，处理完写 eval_case_finished（按完成顺序，completed_cases
        为已完成题数，case_index 为本次运行的全局位置）。
    """
    case_bytes = cases_path.read_bytes()
    cases = json.loads(case_bytes)
    if not isinstance(cases, list):
        raise ValueError("evaluation cases must be a JSON list")
    if repeats > 1:
        cases = mark_legacy_frozen_cases(cases_path, cases)
    batch_run_id = run_context.run_id
    # 记下每次检索实际用到的版本（方法、两个 Profile、检索配置版本），不同的才记；工作线程会同时写。
    retrieval_versions: list[dict] = []
    versions_lock = threading.Lock()
    base_retriever = retriever

    def recording_retriever(request: RetrievalRequest) -> RetrievalResult:
        """调用检索函数，把结果里的版本信息记进 retrieval_versions；不记 Hit 或查询原文。"""
        result = base_retriever(request)
        version = {"method": result.method, "embedding_profile_id": result.embedding_profile_id,
                   "rerank_profile_id": result.rerank_profile_id,
                   "retrieval_config_version": result.retrieval_config_version}
        with versions_lock:
            if version not in retrieval_versions:
                retrieval_versions.append(version)
        return result

    graph = build_query_graph(settings, generator=generator, chat_model=chat_model, run_context=run_context,
                              context_source=context_source,
                              structure_format=structure_format, knowledge_reader=knowledge_reader,
                              retriever=recording_retriever if context_source == "retrieval" else retriever,
                              table_chunk_reader=table_chunk_reader,
                              method=method, rerank=rerank, small_to_big=small_to_big)
    query_context = QueryContext(knowledge_scopes=knowledge_scopes or {})
    relevant_tables = relevant_tables or {}
    # 缺 Relevant Set 的题不能按空集合判成"拿全"：开始前就拒绝。
    if context_source in ("retrieval", "agentic"):
        missing = [case["question_id"] for case in cases if case["question_id"] not in relevant_tables]
        if missing:
            raise ValueError(f"no relevant set for questions {missing}")
    middleware = run_context.graph_middleware(row_count=query_result_row_count)
    progress = middleware.logger
    run_started = time.monotonic()
    total_cases = len(cases) * repeats
    progress.info("eval_started", extra={
        "run_id": batch_run_id, "component": "evaluation", "provider": "graph",
        "evidence_mode": "none", "total_cases": total_cases,
    })

    def case_fields(position: int, case: dict, repeat: int) -> dict:
        """一道题的事件公共字段，position 是它在整个运行里从零开始的位置。"""
        fields = {
            "run_id": batch_run_id, "graph_run_id": f"{batch_run_id}:case:{position + 1}",
            "component": "evaluation", "provider": "graph",
            "database_id": case["db_id"], "question_id": case.get("question_id"),
            "case_index": position + 1, "total_cases": total_cases,
        }
        if repeats > 1:
            fields["repeat"] = repeat
        return fields

    # 每题一个位置：哪题先跑完都放回自己的位置，报告的顺序就与完成顺序无关。
    records: list[CaseRecord | None] = [None] * total_cases
    in_flight = {}
    success_count = 0
    failure_count = 0
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        def submit_next(waiting: Iterator[tuple[int, dict]], repeat: int) -> None:
            """还有没提交的题就提交一道；主线程是唯一提交任务的地方。"""
            queued = next(waiting, None)
            if queued is None:
                return
            position, case = queued
            fields = case_fields(position, case, repeat)
            progress.info("eval_case_started", extra=fields)
            config = middleware.config(
                run_id=fields["graph_run_id"], parent_run_id=batch_run_id, database_id=case["db_id"],
                question_id=case.get("question_id"), case_index=position + 1,
            )
            in_flight[pool.submit(_run_case, graph, config, query_context, case, settings, run_context,
                                  context_source=context_source)] = (position, case)

        for repeat in range(1, repeats + 1):
            waiting = enumerate(cases, start=(repeat - 1) * len(cases))
            for _ in range(workers):
                submit_next(waiting, repeat)
            while in_flight:
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                # 先取出同一批已完成的任务，确保工作线程的异常在补发任务前抛出。
                finished = [(in_flight.pop(future), future.result()) for future in done]
                for (position, case), run in finished:
                    fields = case_fields(position, case, repeat)
                    record = _case_record(
                        position, case, run, fields["graph_run_id"], relevant_tables=relevant_tables[case["question_id"]]
                        if context_source in ("retrieval", "agentic") else None)
                    if repeats > 1:
                        record["repeat"] = repeat
                    records[position] = record
                    completed += 1
                    success_count += int(record["execution_match"])
                    failure_count += int(not record["execution_match"])
                    finished_fields = {
                        **fields, "status": record["outcome"], "elapsed_ms": record["latency_ms"],
                        "completed_cases": completed, "success_count": success_count,
                        "failure_count": failure_count,
                        "eta_seconds": round((time.monotonic() - run_started) / completed * (total_cases - completed), 1),
                    }
                    if "error_type" in record:
                        finished_fields["error_type"] = record["error_type"]
                    if context_source == "agentic":
                        finished_fields.update(search_count=record["search_count"], model_calls=record["model_calls"])
                    progress.info("eval_case_finished", extra=finished_fields)
                    # 主线程处理完一道题才提交同一遍的下一道题。
                    submit_next(waiting, repeat)

    completed_records = cast(list[CaseRecord], records)  # 所有已提交的题都已写回各自的位置。
    result = build_report(
        cases_path=cases_path, case_bytes=case_bytes, settings=settings,
        provider="graph", run_id=batch_run_id, records=completed_records,
        evidence_mode="none", prompt_version=AGENT_PROMPT_VERSION if context_source == "agentic" else PROMPT_VERSION,
        graph_version=GRAPH_VERSION,
    )
    result["workers"] = workers
    result["repeats"] = repeats
    if repeats > 1:
        result["repeat_summary"] = summarize_repeats(completed_records, repeats)
    result["context_source"] = context_source
    if context_source == "retrieval":
        result["retrieval"] = retrieval_versions
        result["tables_complete"] = _tables_complete_summary(completed_records)
    elif context_source == "agentic":
        result["retrieval_trace"] = summarize_retrieval_trace(completed_records)
    summary = result["summary"]
    progress.info("eval_finished", extra={
        "run_id": batch_run_id, "component": "evaluation", "provider": "graph",
        "status": result["status"], "completed_cases": summary["total"],
        "total_cases": summary["total"], "success_count": summary["success"],
        "failure_count": summary["failure"],
        "elapsed_ms": round((time.monotonic() - run_started) * 1000, 3),
    })
    return result
