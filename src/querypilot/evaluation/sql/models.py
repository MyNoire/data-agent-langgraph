"""评测领域公开类型，保持历史 JSON 字段。"""

from typing import Literal, NotRequired, TypedDict

EvalProvider = Literal["fixture", "model", "graph"]
CaseOutcome = Literal["matched", "mismatched", "error"]
RunStatus = Literal["completed", "model_unavailable", "no_predictions"]


class SearchRecord(TypedDict):
    """一次自主检索的私有记录。"""

    query: str | None
    tables: NotRequired[list[str]]
    error_type: NotRequired[str]


class ModelFailure(TypedDict):
    """模型节点一次失败尝试的私有诊断，调用和尝试序号均从 1 开始。"""

    node: str
    model_call: int
    attempt: int
    error_type: str
    http_status: NotRequired[int]
    error_code: NotRequired[str]
    request_id: NotRequired[str]


class CaseRecord(TypedDict):
    """一题的原始评测记录；SQL、问题和错误详情只写入非公开结果。"""

    index: int
    question_id: int | str | None
    database_id: str
    question: str
    evidence_used: bool
    valid_sql: bool
    execution_match: bool
    content_match: bool
    outcome: NotRequired[CaseOutcome]
    latency_ms: NotRequired[float]
    predicted_sql: NotRequired[str]
    error: NotRequired[str]
    error_type: NotRequired[str]
    graph_run_id: NotRequired[str]
    repeat: NotRequired[int]
    row_count: NotRequired[int]
    frozen: NotRequired[bool]
    prompt_tokens: NotRequired[int | None]
    completion_tokens: NotRequired[int | None]
    tables_complete: NotRequired[bool]
    search_count: NotRequired[int]
    model_calls: NotRequired[int]
    model_retries: NotRequired[int]
    model_failures: NotRequired[list[ModelFailure]]
    complete_at_search: NotRequired[int | None]
    searches: NotRequired[list[SearchRecord]]


class EvalSummary(TypedDict):
    """供 CLI、原始结果和进度事件复用的累计计数。"""

    total: int
    success: int
    failure: int
    mismatch: int
    error: int
    no_prediction: int
    valid_sql: int
    content_match: int


class EvalReport(TypedDict):
    """保留既有 JSON 字段的整批评测结果。"""

    dataset: str
    dataset_sha256: str
    provider: EvalProvider
    status: RunStatus
    run_id: str
    summary: EvalSummary
    evidence_mode: str | None
    model: str | None
    model_base_url: str | None
    model_temperature: float | None
    prompt_version: str | None
    count: int
    max_rows: int
    query_timeout_ms: int
    max_response_bytes: int
    valid_sql_rate: float | None
    execution_accuracy: float | None
    content_match_rate: float | None
    p50_latency_ms: float | None
    p95_latency_ms: float | None
    records: list[CaseRecord]
    token_usage: NotRequired[dict[str, dict]]
    graph_version: NotRequired[str]
    workers: NotRequired[int]
    repeats: NotRequired[int]
    repeat_summary: NotRequired[dict]
    context_source: NotRequired[str]
    structure_format: NotRequired[str]
    schema_render_version: NotRequired[str]
    knowledge_scopes: NotRequired[dict[str, dict[str, str]]]
    method: NotRequired[str]
    rerank: NotRequired[bool]
    top_k: NotRequired[int]
    small_to_big: NotRequired[bool]
    retrieval: NotRequired[list[dict[str, str | None]]]
    tables_complete: NotRequired[dict[str, dict]]
    retrieval_trace: NotRequired[dict]
    retrieval_limit: NotRequired[int]

