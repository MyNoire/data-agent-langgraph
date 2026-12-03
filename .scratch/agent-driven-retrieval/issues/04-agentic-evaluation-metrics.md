# 04: 评测支持 agentic 和轨迹指标

**What to build:** `eval graph --context-source agentic` 可以运行，报告给出轨迹指标：每题的检索次数和模型调用次数、按全部检索命中的表的并集判断的拿全、第几次检索拿全、检索次数分布、0 次检索的题、`retrieval_limit` 的题、拿全的时机、过度检索的近似。模型写的查询文本只进私有逐题记录。见 [spec](../spec.md)「实现决定 / 评测」。

**Blocked by:** 03

**Status:** ready-for-agent

**分工：** Claude 用 TDD 完成（评测运行器属于工程部分）。

**用户故事：** 27–39

- [ ] `agentic` 和 `retrieval` 一样需要 `--retrieval-cases`；带 `--method`、`--no-rerank` 或 `--small-to-big` 时开始前报错，不留运行记录
- [ ] 评测从 tool 的结构化结果读每次检索命中的表和失败类别，从消息读查询文本，不另外包装检索函数
- [ ] 测试：逐题记录 `search_count`、`model_calls`、`tables_complete`（并集；0 次检索为 false）、`complete_at_search`（没拿全为空）
- [ ] 测试：私有记录里的 `searches` 按次序给出每次的查询文本和命中的表，失败的那次记类别
- [ ] 测试：汇总给出检索次数分布和平均值、0 次检索的题数和其中的内容匹配数、`retrieval_limit` 题数、拿全的时机（第一次 / 之后 / 没拿全，各带匹配数，整体和分库各一份）、过度检索近似题数
- [ ] 测试：失败的题按类别记录（不能重试的检索类别、`retrieval_limit`）
- [ ] 测试：token 合计沿用现有 `token_usage` 统计，数值是各次调用之和
- [ ] 测试：`export-public` 带次数、`complete_at_search`，不带 `searches`；日志和运行事件里没有查询文本
- [ ] 报告记下图版本、`agent-v1`、上限 5、固定检索配置、`columns`、渲染版本和各库的 Scope
- [ ] SQL 评测文档写明 `agentic` 的用法和各项指标的含义，注明过度检索只是近似
- [ ] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## Comments
