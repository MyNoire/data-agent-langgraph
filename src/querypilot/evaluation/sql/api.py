"""SQL 评测完整操作：明确选择模式，保留领域报告，不包含模型策略。"""

from collections.abc import Callable
from hashlib import sha256
import json
from pathlib import Path

from langchain_core.language_models import BaseChatModel

from querypilot.querying.api import (
    GRAPH_VERSION, KNOWLEDGE_SOURCES, RETRIEVAL_CALL_LIMIT, RETRIEVAL_TOP_K, SCHEMA_RENDER_VERSION,
    ContextSource, StructureFormat,
)
from querypilot.retrieval.api import (
    KnowledgeScope, RetrievalHit, RetrievalMethod, RetrievalRequest, RetrievalResult, load_scope_chunks,
    load_table_chunks, retrieve_knowledge, shared_retriever,
)
from querypilot.runtime.api import Settings, sanitize_private, task_run
from querypilot.sql_generation.api import AGENT_PROMPT_VERSION, PROMPT_VERSION, SqlGenerator, generate_sql
from .models import CaseRecord, CaseOutcome, EvalReport, EvalSummary
from ._cases import SqlCaseSetError, select_database_cases
from ._compare import content_match, strict_execution_match
from ._reports import export_public, read_report


def _knowledge_fields(context_source: ContextSource | None, structure_format: StructureFormat,
                      knowledge_scopes: dict[str, KnowledgeScope] | None, method: RetrievalMethod,
                      rerank: bool, small_to_big: bool) -> dict:
    """记录知识来源的结构写法、渲染版本、Scope，以及检索设置与自主检索上限。"""
    if context_source not in KNOWLEDGE_SOURCES:
        return {}
    fields: dict = {"structure_format": "columns" if context_source == "agentic" else structure_format,
              "schema_render_version": SCHEMA_RENDER_VERSION,
              "knowledge_scopes": {
                  database_id: scope.model_dump() for database_id, scope in (knowledge_scopes or {}).items()}}
    if context_source == "retrieval":
        fields.update(method=method, rerank=rerank, top_k=RETRIEVAL_TOP_K, small_to_big=small_to_big)
    elif context_source == "agentic":
        fields.update(method="hybrid", rerank=True, top_k=RETRIEVAL_TOP_K, retrieval_limit=RETRIEVAL_CALL_LIMIT)
    return fields


def sql_run_config(cases_path: Path, settings: Settings, provider: str, evidence_mode: str, *,
                   workers: int | None = None, repeats: int = 1, context_source: ContextSource | None = None,
                   structure_format: StructureFormat = "columns",
                   knowledge_scopes: dict[str, KnowledgeScope] | None = None,
                   method: RetrievalMethod | None = None, rerank: bool = True, small_to_big: bool = False,
                   relevant_tables: dict[int, list[str]] | None = None) -> dict:
    """SQL 评测写进运行配置的参数；命令行和 run_direct/run_graph 用同一份。

    参数：cases_path 为题集路径，settings 为运行配置，provider 和 evidence_mode 为评测模式；
        workers、repeats 和 context_source 用于图评测，repeats 默认为 1。
        读知识库的来源记录结构写法、渲染版本和 Scope。retrieval 记录检索设置，agentic 记录固定检索设置与上限。
        relevant_tables（题号 → Relevant Set 的表）用于检查各检索题的标注是否齐全。
    返回：不含题目、SQL 或完整设置的配置字典；读取题集计算摘要，I/O 错误原样传播。
    异常：Scope 或 Relevant Set 缺失，以及检索设置与来源不相容，均在建立运行记录前抛出 ValueError。
    """
    if type(repeats) is not int or repeats < 1:
        raise ValueError("repeats must be an integer of at least 1")
    if context_source == "agentic" and (method is not None or not rerank or small_to_big):
        raise ValueError("agentic uses fixed retrieval settings: hybrid, rerank, and no small-to-big")
    if small_to_big and context_source != "retrieval":
        raise ValueError(f"small_to_big only applies to context_source 'retrieval', got {context_source!r}")
    case_bytes = cases_path.read_bytes()
    if context_source in KNOWLEDGE_SOURCES:
        databases = {case["db_id"] for case in json.loads(case_bytes)}
        scopes = knowledge_scopes or {}
        missing = sorted(databases - scopes.keys())
        if missing:
            raise ValueError(f"no knowledge scope for databases {missing}")
        mismatched = sorted(database for database in databases if scopes[database].database_id != database)
        if mismatched:
            raise ValueError(f"knowledge scope does not match databases {mismatched}")
    if context_source in ("retrieval", "agentic"):
        missing_cases = [case["question_id"] for case in json.loads(case_bytes)
                         if case["question_id"] not in (relevant_tables or {})]
        if missing_cases:
            raise ValueError(f"no relevant set for questions {missing_cases}")
    prompt_version = AGENT_PROMPT_VERSION if context_source == "agentic" else PROMPT_VERSION
    return {"mode": "sql", "dataset_sha256": sha256(case_bytes).hexdigest(), "provider": provider,
            "evidence_mode": evidence_mode if provider != "fixture" else None,
            "prompt_version": prompt_version if provider != "fixture" else None,
            "graph_version": GRAPH_VERSION if provider == "graph" else None,
            "model": settings.model_name if provider != "fixture" else None,
            "model_base_url": settings.model_base_url if provider != "fixture" else None,
            "model_temperature": settings.model_temperature if provider != "fixture" else None,
            "max_rows": settings.max_rows, "query_timeout_ms": settings.query_timeout_ms,
            "max_response_bytes": settings.max_response_bytes,
            **({} if workers is None else {"workers": workers}),
            **({"repeats": repeats} if provider == "graph" else {}),
            **({} if context_source is None else {"context_source": context_source}),
            **_knowledge_fields(context_source, structure_format, knowledge_scopes, method or "hybrid", rerank, small_to_big)}


def run_direct(cases_path: Path, settings: Settings, *, provider: str = "model",
               evidence_mode: str = "none", generator: SqlGenerator | None = None,
               run_context=None) -> EvalReport:
    """完整运行 direct 评测并保存私有报告。

    参数：题集、配置、fixture/model、none/oracle、四参生成器、可选外层上下文。
    返回：原 EvalReport；模型异常按原规则逐题记录，查库失败中止批次。
    副作用：只读数据库；model 可调用模型。顶级运行创建并关闭，嵌套只复用。
    """
    from ._direct import run_direct as perform

    if provider not in {"model", "fixture"} or evidence_mode not in {"none", "oracle"}:
        raise ValueError("invalid evaluation mode")
    owned = run_context is None
    with task_run("evaluation", settings, run_context=run_context, command="direct", private=True,
                  config=sql_run_config(cases_path, settings, provider, evidence_mode)) as context:
        result = perform(cases_path, settings, provider=provider, evidence_mode=evidence_mode,
                         generator=generator or generate_sql, run_context=context)
        secrets = (settings.model_api_key,) if settings.model_api_key != "local" else ()
        result = sanitize_private(result, secrets=secrets)
        if owned:
            context.complete(result)
        return result


def run_graph(cases_path: Path, settings: Settings, *, generator: SqlGenerator | None = None,
              chat_model: BaseChatModel | None = None,
              workers: int = 1, repeats: int = 1, context_source: ContextSource = "schema",
              structure_format: StructureFormat = "columns",
              knowledge_scopes: dict[str, KnowledgeScope] | None = None,
              knowledge_reader: Callable[[KnowledgeScope], list[RetrievalHit]] | None = None,
              method: RetrievalMethod | None = None, rerank: bool = True, small_to_big: bool = False,
              retriever: Callable[[RetrievalRequest], RetrievalResult] | None = None,
              table_chunk_reader: Callable[[KnowledgeScope, list[str]], dict[str, str]] | None = None,
              relevant_tables: dict[int, list[str]] | None = None,
              run_context=None) -> EvalReport:
    """完整运行单图评测并保存私有报告。

    参数：题集、配置、固定或真实生成器、同时在跑的题数 workers（默认 1）、重复遍数 repeats（默认 1）、编译查询图用的
        context_source（默认 schema）和 structure_format（默认 columns），需要读知识库的来源接收 Scope 对照表。
        retrieval 可设置方法、重排和 Small-to-Big。agentic 使用固定的 hybrid、重排和 columns，测试可注入 chat_model。
        两个检索来源都接收题号到 Relevant Set 的表的映射，可注入检索函数和表 Chunk 读取函数。
    返回：EvalReport，records 按题集顺序；题内的错误记在那一题上并继续，一道预测都没有时两个比率为 None。
        retrieval 给出实际用到的检索版本和表是否拿全。agentic 给出每题的检索轨迹和汇总指标。
    异常：输入不符合来源要求时，在建立运行记录前抛出 ValueError（见 sql_run_config）。
    副作用：读取 SQLite，可调用模型，knowledge 来源每题读一次知识库；一个批次一份运行，子题不另建根。
    """
    from ._graph import run_graph as perform

    owned = run_context is None
    with task_run("evaluation", settings, run_context=run_context, command="graph", private=True,
                  config=sql_run_config(cases_path, settings, "graph", "none", workers=workers, repeats=repeats,
                                        context_source=context_source, structure_format=structure_format,
                                        knowledge_scopes=knowledge_scopes, method=method, rerank=rerank,
                                        small_to_big=small_to_big, relevant_tables=relevant_tables)) as context:
        method = method or "hybrid"
        if retriever is None:
            retriever = shared_retriever(method, rerank) if context_source == "retrieval" else retrieve_knowledge
        result = perform(cases_path, settings, generator=generator or generate_sql, chat_model=chat_model,
                         workers=workers, repeats=repeats,
                         context_source=context_source, structure_format=structure_format,
                         knowledge_scopes=knowledge_scopes or {},
                         knowledge_reader=knowledge_reader or load_scope_chunks, method=method, rerank=rerank,
                         small_to_big=small_to_big, retriever=retriever, table_chunk_reader=table_chunk_reader or load_table_chunks,
                         relevant_tables=relevant_tables, run_context=context)
        result.update(_knowledge_fields(context_source, structure_format, knowledge_scopes, method, rerank,
                                        small_to_big))
        secrets = (settings.model_api_key,) if settings.model_api_key != "local" else ()
        result = sanitize_private(result, secrets=secrets)
        if owned:
            context.complete(result)
        return result


__all__ = [
    "content_match", "strict_execution_match", "run_direct", "run_graph", "sql_run_config", "read_report", "export_public", "select_database_cases", "SqlCaseSetError",
    "CaseRecord", "CaseOutcome", "EvalReport", "EvalSummary",
]
