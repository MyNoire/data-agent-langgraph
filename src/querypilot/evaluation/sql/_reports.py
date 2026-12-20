"""显式读取历史报告或完整运行目录，按原白名单排他导出。"""

import json
import math
from collections import Counter
from pathlib import Path
from typing import cast

from querypilot.runtime.api import publish_json, read_run_result
from ._results import summarize_retrieval_trace
from .models import CaseRecord

TOP_LEVEL = (
    "dataset_sha256", "provider", "status", "run_id", "summary", "evidence_mode", "model",
    "model_temperature", "prompt_version", "graph_version", "count", "max_rows", "query_timeout_ms",
    "max_response_bytes", "valid_sql_rate", "execution_accuracy", "content_match_rate", "p50_latency_ms", "p95_latency_ms",
    "workers", "token_usage", "context_source", "structure_format", "schema_render_version", "knowledge_scopes",
    "method", "rerank", "top_k", "small_to_big", "retrieval", "tables_complete",
)
RECORD = (
    "index", "question_id", "database_id", "graph_run_id", "evidence_used", "predicted_sql",
    "valid_sql", "execution_match", "content_match", "outcome", "latency_ms", "frozen", "prompt_tokens", "completion_tokens",
    "tables_complete",
)


def read_report(source: Path) -> dict:
    """读取明确给定的旧 JSON 或完整新运行目录，返回原字段，不改写或选择最新。

    参数：source 为现有文件或运行目录。异常：OSError/ValueError/RunArtifactError。
    """
    source = Path(source)
    is_run_directory = source.is_dir()
    raw = read_run_result(source) if is_run_directory else json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("records"), list):
        raise ValueError("invalid evaluation report")
    if not all(isinstance(record, dict) for record in raw["records"]):
        raise ValueError("invalid evaluation records")
    if is_run_directory:
        _validate_run_report(raw)
    return raw


def _number(value, *, nullable: bool = False) -> bool:
    """判断有限非负JSON数值；排除bool，nullable仅允许明确的None。"""
    if value is None:
        return nullable
    if type(value) is int:
        return value >= 0
    return type(value) is float and math.isfinite(value) and value >= 0


def _validate_run_report(raw: dict) -> None:
    """校验当前完整运行的报告形状与计数一致性；失败拒绝，绝不修补原结果。

    参数：已通过运行终态检查的JSON对象。返回None，损坏时抛ValueError。
    仅用于新运行目录；历史显式JSON继续使用读取入口原有的宽松规则。
    """
    required_text = ("dataset", "dataset_sha256", "provider", "status", "run_id")
    nullable_text = ("evidence_mode", "model", "model_base_url", "prompt_version")
    integer_fields = ("count", "max_rows", "query_timeout_ms", "max_response_bytes")
    number_fields = ("model_temperature", "valid_sql_rate", "execution_accuracy", "p50_latency_ms", "p95_latency_ms")
    if any(type(raw.get(key)) is not str for key in required_text):
        raise ValueError("invalid evaluation report text fields")
    if any(key not in raw or (raw[key] is not None and type(raw[key]) is not str) for key in nullable_text):
        raise ValueError("invalid evaluation report nullable fields")
    if any(type(raw.get(key)) is not int or raw[key] < (0 if key == "count" else 1) for key in integer_fields):
        raise ValueError("invalid evaluation report integer fields")
    if any(key not in raw or not _number(raw[key], nullable=True) for key in number_fields):
        raise ValueError("invalid evaluation report numeric fields")
    if raw["provider"] not in {"fixture", "model", "graph"} or raw["status"] not in {"completed", "model_unavailable", "no_predictions"}:
        raise ValueError("invalid evaluation report mode")
    if raw["evidence_mode"] not in {None, "none", "oracle"}:
        raise ValueError("invalid evaluation evidence mode")
    if "graph_version" in raw and type(raw["graph_version"]) is not str:
        raise ValueError("invalid evaluation graph version")
    if raw["provider"] == "graph" and "graph_version" not in raw:
        raise ValueError("missing evaluation graph version")

    records = raw["records"]
    repeats = raw.get("repeats", 1)
    if type(repeats) is not int or repeats < 1:
        raise ValueError("invalid evaluation repeat count")
    questions_per_repeat, remainder = divmod(len(records), repeats)
    if remainder:
        raise ValueError("inconsistent evaluation repeat count")
    for index, record in enumerate(records):
        text_fields = ("database_id", "question", "outcome")
        flags = ("evidence_used", "valid_sql", "execution_match")
        if any(type(record.get(key)) is not str for key in text_fields):
            raise ValueError("invalid evaluation case text fields")
        if any(type(record.get(key)) is not bool for key in flags):
            raise ValueError("invalid evaluation case flags")
        if "question_id" not in record or (record["question_id"] is not None and type(record["question_id"]) not in (int, str)):
            raise ValueError("invalid evaluation question identifier")
        if type(record.get("index")) is not int or record["index"] != index or not _number(record.get("latency_ms")):
            raise ValueError("invalid evaluation case index or latency")
        if repeats > 1 and (type(record.get("repeat")) is not int or record["repeat"] != index // questions_per_repeat + 1):
            raise ValueError("invalid evaluation case repeat")
        if any(key in record and type(record[key]) is not str for key in ("predicted_sql", "error", "error_type", "graph_run_id")):
            raise ValueError("invalid evaluation optional case text")
        if "row_count" in record and (type(record["row_count"]) is not int or record["row_count"] < 0):
            raise ValueError("invalid evaluation case row count")
        if raw["provider"] == "graph" and record.get("graph_run_id") != f"{raw['run_id']}:case:{index + 1}":
            raise ValueError("invalid evaluation child run identifier")
        outcome = "error" if "error" in record else "matched" if record["execution_match"] else "mismatched"
        if record["outcome"] != outcome or (record["execution_match"] and not record["valid_sql"]):
            raise ValueError("inconsistent evaluation case outcome")

    outcomes = Counter(record["outcome"] for record in records)
    expected_counts = {
        "total": len(records), "success": outcomes["matched"], "mismatch": outcomes["mismatched"],
        "error": outcomes["error"], "failure": outcomes["mismatched"] + outcomes["error"],
        "no_prediction": sum("predicted_sql" not in record for record in records),
        "valid_sql": sum(record["valid_sql"] for record in records),
    }
    summary = raw.get("summary")
    if raw["count"] != len(records) or not isinstance(summary, dict):
        raise ValueError("inconsistent evaluation record count")
    if any(type(summary.get(key)) is not int or summary[key] != value for key, value in expected_counts.items()):
        raise ValueError("inconsistent evaluation summary counts")
    expected_status = "completed"
    if records and expected_counts["no_prediction"] == len(records):
        expected_status = {"model": "model_unavailable", "graph": "no_predictions"}.get(raw["provider"], "completed")
    if raw["status"] != expected_status:
        raise ValueError("inconsistent evaluation report status")
    rates_available = bool(records) and expected_status == "completed"
    for key in ("valid_sql_rate", "execution_accuracy"):
        if rates_available and (raw[key] is None or raw[key] > 1):
            raise ValueError("invalid evaluation report rates")
        if not rates_available and raw[key] is not None:
            raise ValueError("invalid evaluation report rates")


def export_public(source: Path, destination: Path) -> dict:
    """按字段白名单导出，返回导出数据；目标已存在时拒绝覆盖。

    参数：source 是显式报告位置，destination 是新文件。
    副作用：新建父目录及结果文件，直接生成和没有重试记录的固定检索报告可能导出 predicted_sql。
    """
    raw = read_report(source)
    public = {key: raw[key] for key in TOP_LEVEL if key in raw}
    agentic = raw.get("context_source") == "agentic"
    hide_sql = agentic or (
        raw.get("context_source") == "retrieval" and any("model_retries" in row for row in raw["records"])
    )
    fields = tuple(key for key in RECORD if key != "predicted_sql") if hide_sql else RECORD
    records = [{key: record[key] for key in fields if key in record} for record in raw["records"]]
    public["records"] = records
    repeats = raw.get("repeats")
    if type(repeats) is int and repeats >= 1:
        public["repeats"] = repeats
    for original, exported in zip(raw["records"], records):
        repeat = original.get("repeat")
        if type(repeat) is int and repeat >= 1:
            exported["repeat"] = repeat
    if agentic:
        limit = raw.get("retrieval_limit")
        if type(limit) is int and limit > 0:
            public["retrieval_limit"] = limit
        for original, exported in zip(raw["records"], records):
            for key in ("search_count", "model_calls"):
                value = original.get(key)
                if type(value) is int and value >= 0:
                    exported[key] = value
            complete_at = original.get("complete_at_search")
            if "complete_at_search" in original and (complete_at is None or type(complete_at) is int and complete_at > 0):
                exported["complete_at_search"] = complete_at
        # 用已筛选的逐题指标重建汇总，避免透传输入 JSON 中的私有字段。
        if "retrieval_trace" in raw and all(
            "search_count" in record and "complete_at_search" in record and type(record.get("database_id")) is str
            and type(record.get("execution_match")) is bool and type(record.get("content_match")) is bool
            for record in records
        ):
            summary_records = [dict(record, error_type=original.get("error_type"))
                               for original, record in zip(raw["records"], records)]
            public["retrieval_trace"] = summarize_retrieval_trace(cast(list[CaseRecord], summary_records))
    publish_json(destination, public)
    return public
