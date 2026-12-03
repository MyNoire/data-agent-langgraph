# 03: 两个失败出口

**What to build:** 自主检索有两个确定的失败出口，不让模型转述：tool 返回不能重试的失败时，请求以 `KnowledgeRetrievalError` 结束，类别和原因沿用 tool 的结构化结果，之后不再调用模型；可以重试的失败（`no_match`、`input_error`）回给模型改写查询。每道题最多调用 5 次 `search_knowledge`，一批调用会使总数超过 5 次时整批不执行，以 `AgentLimitError("retrieval_limit")` 失败。见 [spec](../spec.md)「实现决定 / 图」。

**Blocked by:** 02

**Status:** ready-for-human

**分工：**

- Claude：`AgentLimitError`、上限常量、两个失败出口节点；一次写一个失败的图级测试并说明它验证什么，然后停下。
- 用户：扩展两个路由函数。agent 之后加上超限判断；tools 之后加上不能重试时去失败出口。Claude 审查，不代写。

**用户故事：** 13–18

- [ ] 测试：第一次检索 `no_match`，模型改写后第二次成功，最终交出 SQL
- [ ] 测试：`input_error` 同样回给模型
- [ ] 测试：不能重试的类别（至少覆盖 `scope_not_configured` 和一种检索层类别）以 `KnowledgeRetrievalError` 结束，类别与 tool 给出的相同，之后假模型没有再被调用
- [ ] 测试：一批里有多个调用、其中一个不能重试时，按消息顺序取第一个不能重试的类别
- [ ] 测试：第 5 次检索可以执行
- [ ] 测试：已执行 4 次时，一批 2 个并行调用整批不执行（检索函数没有被调用），以 `retrieval_limit` 失败
- [ ] 测试：超限不强制模型交卷；超限之后不再调用模型
- [ ] `AgentLimitError` 带 `error_type`，从 querying 的 api 导出
- [ ] 模块文档写明两个出口和上限
- [ ] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## Comments
