"""定义评测结果的数据形状，并集中计算逐题与整批的公共字段。"""

import hashlib
import json
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any, Literal, Mapping, NotRequired, TypedDict

from querypilot.runtime.api import Settings


from .models import CaseRecord, EvalSummary, EvalReport, EvalProvider, RunStatus


def new_case_record(index: int, case: Mapping[str, Any], *, evidence_used: bool,
                    graph_run_id: str | None = None) -> CaseRecord:
    """创建一题的公共记录，不提前写入尚未发生的预测或结果。

    参数:
        index: 从零开始的题目索引。
        case: 至少含 db_id、question 的题集条目；带 frozen（是否属于冻结集）时原样写进记录。
        evidence_used: 本题是否向模型提供了标注证据。
        graph_run_id: 单图评测的逐题图运行 ID；其他模式为空。
    返回:
        默认尚未成功执行、尚未匹配的 CaseRecord。
    """
    record: CaseRecord = {
        "index": index, "question_id": case.get("question_id"),
        "database_id": case["db_id"], "question": case["question"],
        "evidence_used": evidence_used, "valid_sql": False,
        "execution_match": False, "content_match": False,
    }
    if graph_run_id is not None:
        record["graph_run_id"] = graph_run_id
    if "frozen" in case:
        record["frozen"] = case["frozen"]
    return record


def finish_case_record(record: CaseRecord, started: float, *, finished: float | None = None) -> CaseRecord:
    """根据错误或执行匹配结果给一题定类并计算耗时。

    参数:
        record: 已写入预测、执行结果或错误的当前记录。
        started: 本题开始时的 ``time.monotonic()`` 值。
        finished: 本题结束时的 ``time.monotonic()`` 值；不传时取调用这一刻。
    返回:
        原记录对象，新增 outcome 与 latency_ms 两个字段。
    """
    record["outcome"] = (
        "error" if "error" in record else "matched" if record["execution_match"] else "mismatched"
    )
    ended = time.monotonic() if finished is None else finished
    record["latency_ms"] = round((ended - started) * 1000, 3)
    return record


def summarize_records(records: list[CaseRecord]) -> EvalSummary:
    """统计互斥结果类别及两个可重叠的诊断计数。

    参数:
        records: 已经调用 ``finish_case_record`` 的逐题记录。
    返回:
        success、mismatch、error 的互斥计数及总数（按严格执行匹配）；no_prediction
        是 error 中可能出现的子集，valid_sql 和 content_match（内容匹配的题数）是独立计数。
    """
    outcomes = Counter(record["outcome"] for record in records)
    return {
        "total": len(records), "success": outcomes["matched"],
        "failure": outcomes["mismatched"] + outcomes["error"],
        "mismatch": outcomes["mismatched"], "error": outcomes["error"],
        "no_prediction": sum("predicted_sql" not in record for record in records),
        "valid_sql": sum(record["valid_sql"] for record in records),
        "content_match": sum(record["content_match"] for record in records),
    }


def summarize_token_usage(records: list[CaseRecord]) -> dict[str, dict]:
    """汇总两项 token 用量，各自只对有值的题统计。

    参数:
        records: 逐题记录；没有调用模型的题没有用量字段，接口没返回用量的题用量为 None。
    返回:
        prompt_tokens 和 completion_tokens 各一份：有值的题数 count、总数 total、平均数 mean
        和中位数 median；一道有值的题都没有时后三项为 None。
    """
    usage = {}
    for key in ("prompt_tokens", "completion_tokens"):
        values = [record[key] for record in records if record.get(key) is not None]
        usage[key] = {
            "count": len(values), "total": sum(values) if values else None,
            "mean": statistics.fmean(values) if values else None,
            "median": float(statistics.median(values)) if values else None,
        }
    return usage


def _completion_timing(records: list[CaseRecord]) -> dict:
    """按首次拿全的时机统计题数、严格匹配数和内容匹配数。"""
    timing = {key: {"cases": 0, "matched": 0, "content_matched": 0} for key in ("first", "later", "incomplete")}
    for record in records:
        at = record["complete_at_search"]
        group = timing["incomplete" if at is None else "first" if at == 1 else "later"]
        group["cases"] += 1
        group["matched"] += record["execution_match"]
        group["content_matched"] += record["content_match"]
    return timing


def summarize_retrieval_trace(records: list[CaseRecord]) -> dict:
    """汇总自主检索调用数、拿全时机和过度检索近似值。"""
    counts = Counter(record["search_count"] for record in records)
    databases: dict[str, list[CaseRecord]] = {}
    for record in records:
        databases.setdefault(record["database_id"], []).append(record)
    return {
        "search_count_distribution": {str(count): cases for count, cases in sorted(counts.items())},
        "mean_search_count": sum(record["search_count"] for record in records) / len(records) if records else None,
        "zero_search": {"cases": counts[0], "content_matched": sum(
            record["content_match"] for record in records if record["search_count"] == 0)},
        "retrieval_limit_cases": sum(record.get("error_type") == "retrieval_limit" for record in records),
        "potential_over_retrieval_cases": sum(
            record["complete_at_search"] == 1 and record["search_count"] > 1 for record in records),
        "completion_timing": {
            "overall": _completion_timing(records),
            "by_database": {database: _completion_timing(group) for database, group in databases.items()},
        },
    }


def summarize_repeats(records: list[CaseRecord], repeats: int) -> dict:
    """按遍次统计两种匹配，并按题集位置计算非冻结题的 pass^k。"""
    questions_per_repeat = len(records) // repeats
    rounds = [records[i * questions_per_repeat:(i + 1) * questions_per_repeat] for i in range(repeats)]
    metrics: tuple[tuple[str, Literal["execution_match", "content_match"]], ...] = (
        ("strict_matched", "execution_match"), ("content_matched", "content_match"),
    )
    splits = (("non_frozen", False), ("frozen", True))
    counts_by_repeat: list[dict[str, dict[str, int]]] = []
    for round_records in rounds:
        counts = {}
        for split, frozen in splits:
            group = [record for record in round_records if (record.get("frozen") is True) == frozen]
            counts[split] = {"cases": len(group), **{
                name: sum(record["outcome"] != "error" and record[key] for record in group)
                for name, key in metrics}}
        counts_by_repeat.append(counts)

    mean_and_range: dict[str, dict[str, dict[str, float | int]]] = {}
    for split, _ in splits:
        mean_and_range[split] = {}
        for name, _ in metrics:
            values = [round_counts[split][name] for round_counts in counts_by_repeat]
            mean_and_range[split][name] = {"mean": statistics.fmean(values), "min": min(values), "max": max(values)}

    non_frozen = [attempts for attempts in zip(*rounds, strict=True) if attempts[0].get("frozen") is not True]
    pass_k = {"cases": len(non_frozen), **{
        name: sum(all(record["outcome"] != "error" and record[key] for record in attempts) for attempts in non_frozen)
        for name, key in metrics}}
    return {
        "by_repeat": [{"repeat": number, **counts} for number, counts in enumerate(counts_by_repeat, start=1)],
        "mean_and_range": mean_and_range,
        "pass_k": pass_k,
    }


def build_report(*, cases_path: Path, case_bytes: bytes, settings: Settings,
                 provider: EvalProvider, run_id: str, records: list[CaseRecord],
                 evidence_mode: str | None, prompt_version: str | None,
                 graph_version: str | None = None) -> EvalReport:
    """用共同规则构建可序列化的整批评测结果。

    参数:
        cases_path: 题集路径；写入 dataset 字段。
        case_bytes: 原始题集字节；计算可复核的 SHA-256。
        settings: 模型标识及 SQL 执行上限。
        provider: fixture、model 或 graph。
        run_id: 本次批次 ID。
        records: 完成并分类的逐题记录。
        evidence_mode: 使用的证据模式；fixture 为 None。
        prompt_version: 实际使用的 Prompt 版本；fixture 为 None。
        graph_version: 单图实现版本；其他模式为空。
    返回:
        EvalReport，其中 execution_accuracy 是严格执行匹配率，content_match_rate 是内容匹配率，
        token_usage 是两项用量的汇总。没有任何预测时这两个比例和有效 SQL 率为 None，避免把服务不可用算成 0%。
    """
    summary = summarize_records(records)
    no_predictions = bool(records) and summary["no_prediction"] == len(records)
    status: RunStatus = "completed"
    if no_predictions and provider == "model":
        status = "model_unavailable"
    elif no_predictions and provider == "graph":
        status = "no_predictions"
    model_used = provider != "fixture"
    latencies = sorted(record["latency_ms"] for record in records)
    rate_available = bool(records) and status == "completed"
    report: EvalReport = {
        "dataset": str(cases_path),
        "dataset_sha256": hashlib.sha256(case_bytes).hexdigest(),
        "provider": provider, "status": status, "run_id": run_id,
        "summary": summary, "evidence_mode": evidence_mode,
        "model": settings.model_name if model_used else None,
        "model_base_url": settings.model_base_url if model_used else None,
        "model_temperature": settings.model_temperature if model_used else None,
        "prompt_version": prompt_version, "count": len(records),
        "max_rows": settings.max_rows,
        "query_timeout_ms": settings.query_timeout_ms,
        "max_response_bytes": settings.max_response_bytes,
        "valid_sql_rate": summary["valid_sql"] / len(records) if rate_available else None,
        "execution_accuracy": summary["success"] / len(records) if rate_available else None,
        "content_match_rate": summary["content_match"] / len(records) if rate_available else None,
        "p50_latency_ms": statistics.median(latencies) if latencies else None,
        "p95_latency_ms": latencies[min(len(latencies) - 1, int(len(latencies) * .95))] if latencies else None,
        "token_usage": summarize_token_usage(records),
        "records": records,
    }
    if graph_version is not None:
        report["graph_version"] = graph_version
    return report


