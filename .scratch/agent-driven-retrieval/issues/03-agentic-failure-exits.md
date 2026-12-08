# 03: 两个失败出口

**What to build:** 自主检索有两个确定的失败出口，不让模型转述：tool 返回不能重试的失败时，请求以 `KnowledgeRetrievalError` 结束，类别和原因沿用 tool 的结构化结果，之后不再调用模型；可以重试的失败（`no_match`、`input_error`）回给模型改写查询。每道题最多调用 5 次 `search_knowledge`，一批调用会使总数超过 5 次时整批不执行，以 `AgentLimitError("retrieval_limit")` 失败。见 [spec](../spec.md)「实现决定 / 图」。

**Blocked by:** 02

**Status:** done

**分工：**

- Claude：`AgentLimitError`、上限常量、两个失败出口节点；一次写一个失败的图级测试并说明它验证什么，然后停下。
- 用户：扩展两个路由函数。agent 之后加上超限判断；tools 之后加上不能重试时去失败出口。Claude 审查，不代写。

**用户故事：** 13–18

- [x] 测试：第一次检索 `no_match`，模型改写后第二次成功，最终交出 SQL
- [x] 测试：`input_error` 同样回给模型
- [x] 测试：不能重试的类别（至少覆盖 `scope_not_configured` 和一种检索层类别）以 `KnowledgeRetrievalError` 结束，类别与 tool 给出的相同，之后假模型没有再被调用
- [x] 测试：一批里有多个调用、其中一个不能重试时，按消息顺序取第一个不能重试的类别
- [x] 测试：第 5 次检索可以执行
- [x] 测试：已执行 4 次时，一批 2 个并行调用整批不执行（检索函数没有被调用），以 `retrieval_limit` 失败
- [x] 测试：超限不强制模型交卷；超限之后不再调用模型
- [x] `AgentLimitError` 带 `error_type`，从 querying 的 api 导出
- [x] 模块文档写明两个出口和上限
- [x] 工单相关单元测试和架构测试通过，记录实际命令与结果。全量单元测试在规格全部工单完成后运行

## Comments

2026-12-06 首轮结对。

- 图级用例让模型请求检索，运行时 context 不含当前库的 Scope。预期查询抛出 `KnowledgeRetrievalError`，类别为 `scope_not_configured`，保留工具给出的原因，模型只调用一次。
- `SearchOutcome` 带失败原因。失败节点已注册，接收 `Send("fail_retrieval", (error_type, reason))` 的参数并抛出对应异常。用户这一棒实现 `route_after_tools`，按消息顺序读取本批工具结果。
- 关闭 LangSmith 追踪后运行 `uv run --no-sync pytest tests/test_graph_agentic_source.py tests/test_retrieval_tool.py -q -p no:cacheprovider --tb=short`，结果为 `1 failed, 54 passed`。唯一失败是当前路由仍返回 `agent`，图没有抛出预期异常。

2026-12-06 第二轮结对。

- 用户写的 `route_after_tools` 通过缺 Scope、可重试失败后改写、同批选择首个不可重试失败的图级用例。
- 已注册 `fail_retrieval_limit` 并提供 `RETRIEVAL_CALL_LIMIT`。新增图级用例先检索 4 次，再让模型在一条回复里请求 2 次。预期整批跳过，抛出 `AgentLimitError("retrieval_limit")`，模型一共调用 5 次。用户这一棒扩展 `route_after_agent`。
- 关闭 LangSmith 追踪后运行 `uv run --no-sync pytest tests/test_graph_agentic_source.py tests/architecture/test_module_boundaries.py -q -p no:cacheprovider --tb=short`，结果为 `1 failed, 94 passed`。唯一失败是超限用例没有抛出预期异常。

2026-12-08 结对完成。

- 用户完成 `route_after_agent` 的超限判断。测试确认历史 4 次检索分开执行或由一次模型回复并行发出时，后续的 2 次请求都会被整批拒绝。历史 4 次后再查 1 次可以执行并正常交出 SQL。
- 关闭 LangSmith 追踪后运行 `uv run --no-sync pytest tests/test_graph_agentic_source.py tests/test_retrieval_tool.py tests/architecture/test_module_boundaries.py -q -p no:cacheprovider --tb=short`，结果为 `139 passed`。
