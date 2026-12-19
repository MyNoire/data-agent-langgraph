# 03 评测区分模型调用与重试并保留失败线索

Status: done
Blocked by: 01, 02

## 要做什么

评测者能从固定检索和自主检索的私有逐题记录里看出模型节点有没有重试、为什么失败、最终是否恢复。见[规格](../spec.md)用户故事 5–6。

## 分工与第一条测试

Codex 用 `run_graph` 做离线 TDD。先复用工单 01 的场景，验证一次检索、两次模型节点调用、一次额外尝试可以同时被正确记录。这道题只产生一条逐题结果。

## 验收条件

- [x] 两条路径都能区分首次成功、重试后成功、不可重试和耗尽次数。首次成功或立即失败计 0 次重试，连续失败 3 次计 2 次重试。
- [x] 私有记录能定位失败的模型节点和尝试序号，保留可取得的异常类别、HTTP 状态码、服务错误码及请求 ID。连接失败没有响应时允许缺失。重试成功后仍能追查先前的失败。
- [x] 并发题目和不同轮次的记录互不混用。耗尽重试时保留本题已完成的检索轨迹及最终异常，其他题继续运行。
- [x] 自主检索的 `model_calls` 仍按节点调用计数，`search_count` 仍按实际检索计数。重试不增加评测样本，不改内容匹配、严格执行匹配和 pass^k 的判定。
- [x] 新增诊断信息不保存请求或响应正文。默认日志和公开导出不泄露问题、SQL、结果行、工具内容、凭据或私有请求 ID。
- [x] 更新评测说明，解释计数示例、两组重试策略及历史报告的适用范围。完成本规格后跑一次全量单元测试，记录命令和结果，不启动付费实验。

## Comments

- 2026-12-19 用户确认，固定检索只对带 `model_retries` 的报告隐藏公开 SQL，包括重试次数为 0 的情况。旧报告沿用原导出规则。私有记录含义见[评测说明](../../../docs/evaluation/sql-evaluation.md#模型调用与重试)。
- 用本地模拟的 503 和成功响应分别验证两个默认客户端，均记录 1 次模型调用、1 次重试和首次请求的 ID。没有调用付费服务。
- 运行 `uv run --no-sync pytest -q tests/test_graph_eval_agentic.py tests/test_graph_eval_retrieval.py tests/test_graph_eval_repeats.py tests/test_graph_eval.py tests/contracts/test_evaluation.py tests/architecture/test_module_boundaries.py::test_production_module_boundaries --tb=short`，108 项通过。
- 全量单元测试 `uv run --no-sync pytest tests --ignore=tests/integration -q --tb=short`，768 项通过，1 项跳过。`uv run --no-sync pytest -q -rs tests/test_knowledge_corpus.py::test_source_policy_rejects_outside_link` 确认系统不允许创建目录符号链接。未运行 PostgreSQL 集成测试。
- 审查补充了整数错误码、响应对象上的状态与请求 ID，以及共享的测试响应构造函数。随后运行 `uv run --no-sync pytest -q tests/test_graph_eval_agentic.py tests/test_graph_eval_retrieval.py tests/test_graph_agentic_source.py::test_agent_propagates_last_error_after_allowed_attempts tests/test_graph_retrieval_source.py::test_fixed_retrieval_limits_http_attempts_on_service_failure --tb=short`，58 项通过，包含全量测试收集后新增的响应对象用例。
