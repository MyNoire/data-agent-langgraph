# 04: 评测支持 agentic 和轨迹指标

**What to build:** `eval graph --context-source agentic` 可以运行，报告给出轨迹指标：每题的检索次数和模型调用次数、按全部检索命中的表的并集判断的拿全、第几次检索拿全、检索次数分布、0 次检索的题、`retrieval_limit` 的题、拿全的时机、过度检索的近似。模型写的查询文本只进私有逐题记录。见 [spec](../spec.md)「实现决定 / 评测」。

**Blocked by:** 03

**Status:** done

**分工：** Claude 用 TDD 完成（评测运行器属于工程部分）。

**用户故事：** 27–39

- [x] `agentic` 和 `retrieval` 一样需要 `--retrieval-cases`。带 `--method`、`--no-rerank` 或 `--small-to-big` 时开始前报错，不留运行记录
- [x] 评测从 tool 的结构化结果读每次检索命中的表和失败类别，从消息读查询文本，不另外包装检索函数
- [x] 测试：逐题记录 `search_count`、`model_calls`、`tables_complete`（表的并集，0 次检索为 false）和 `complete_at_search`（没拿全为空）
- [x] 测试：私有记录里的 `searches` 按次序给出每次的查询文本和命中的表，失败的那次记类别
- [x] 测试：汇总给出检索次数分布和平均值、0 次检索的题数和其中的内容匹配数、`retrieval_limit` 题数、拿全的时机（第一次 / 之后 / 没拿全，各带匹配数，整体和分库各一份）、过度检索近似题数
- [x] 测试：失败的题按类别记录（不能重试的检索类别、`retrieval_limit`）
- [x] 测试：token 合计沿用现有 `token_usage` 统计，数值是各次调用之和
- [x] 测试：`export-public` 带次数和 `complete_at_search`。`searches` 留在私有报告，日志和运行事件不含检索查询文本
- [x] 报告记下图版本、`agent-v1`、上限 5、固定检索配置、`columns`、渲染版本和各库的 Scope
- [x] SQL 评测文档写明 `agentic` 的用法和各项指标的含义，注明过度检索只是近似
- [x] 工单相关单元测试和架构测试通过，记录实际命令与结果。全量单元测试在规格全部工单完成后运行

## Comments

2026-12-08 实现完成。

- `eval graph --context-source agentic` 接入 Scope 和 Relevant Set。评测按工具调用 ID 将模型查询与工具结果配对，读图任务事件统计模型调用，逐题记录和汇总由主线程生成。提前失败的题保留已经收到的模型用量。
- 关闭 LangSmith 追踪后运行 `uv run --no-sync pytest tests/test_graph_eval_agentic.py tests/test_graph_eval.py tests/test_graph_eval_knowledge.py tests/test_graph_eval_retrieval.py tests/test_graph_agentic_source.py tests/contracts/test_cli.py tests/contracts/test_sql_generation.py tests/runtime tests/architecture/test_module_boundaries.py -q --tb=short -p no:cacheprovider`，结果为 `229 passed`。真实模型试跑安排在工单 06。
- 用 `mypy --follow-imports=silent --ignore-missing-imports` 检查六个评测和 CLI 模块，前置提交有 16 项诊断，本次仍有 10 项，均对应前置提交的诊断。

审查修复：建立运行前校验 Scope 对应的库名和所有显式检索开关。实际发起检索时再读取 Embedding 等配置，配置错误按题记录。并行批次意外失败时保留已经执行的调用，空 Relevant Set 在首次检索后记为覆盖。自主检索的公开导出排除可能复述检索词的 SQL，并基于逐题的安全字段重建轨迹汇总。

审查修复后，关闭 LangSmith 追踪并运行 `uv run --no-sync pytest tests/test_graph_eval_agentic.py tests/test_graph_eval.py tests/test_graph_eval_knowledge.py tests/test_graph_eval_retrieval.py tests/test_graph_agentic_source.py tests/test_retrieval_tool.py tests/contracts/test_cli.py tests/contracts/test_sql_generation.py tests/runtime tests/architecture/test_module_boundaries.py -q --tb=short -p no:cacheprovider`，结果为 `279 passed`。同一组 mypy 检查仍有 10 项既有诊断。
