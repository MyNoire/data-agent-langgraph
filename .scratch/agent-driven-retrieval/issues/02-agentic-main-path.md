# 02: 自主检索主路径

**What to build:** 编译查询图时选 `agentic`：模型开始时只看到问题和 `agent-v1` 系统提示，调用 `search_knowledge` 零次或多次后，用一条不带 tool 调用的消息交出 SQL；去掉代码围栏后照常经过 AST 检查和只读执行，输出仍然只有 `sql` 和 `result`。测试注入按脚本回复的假聊天模型，不调用付费服务。本工单只做正常路径，两个失败出口在 03。见 [spec](../spec.md)「实现决定 / 图」「模型与提示词」。

**Blocked by:** 01

**Status:** ready-for-human

**分工：**

- Claude：`langchain-openai` 依赖；sql_generation 里按现有配置构建聊天模型、SQL 文本清理（与 `generate_sql` 共用）、`agent-v1` 初稿；图的状态（`messages`）、agent 节点、tools 节点、take_sql 节点；可注入的聊天模型参数。路由函数先一次写一个失败的图级测试并说明它验证什么，然后停下。
- 用户：两个路由函数的最小版本。agent 之后：有 tool 调用去 tools，没有去 take_sql；tools 之后回到 agent。Claude 审查，不代写。

**用户故事：** 1–12、22–24、26

- [ ] 测试：模型先调用一次 tool、再交出 SQL，图输出与只读执行的结果一致；tool 收到的库和 Scope 来自系统注入
- [ ] 测试：模型一次都不检索直接交出 SQL，也能执行
- [ ] 测试：交出的 SQL 带 Markdown 代码围栏时去掉后再检查
- [ ] 测试：交出空文本或非 SQL 时以 `SqlRejected` 失败；AST 检查允许这个库的全部表
- [ ] 测试：`prompt_tokens`、`completion_tokens` 是各次模型调用之和，有一次缺用量时该项为空
- [ ] 测试：Knowledge Scope 不进图状态和输出
- [ ] 测试：`agentic` 和 small-to-big 一起使用时编译报 `ValueError`
- [ ] 测试：编译 `agentic` 图时同样关闭 LangSmith 追踪
- [ ] 聊天模型沿用模型地址、名称、密钥、60 秒超时，温度只在配置了时传入；模型调用失败照常抛出、不重试
- [ ] `agent-v1` 初稿按 spec 列的几条写成英文，标为待批准（批准在 06）
- [ ] `GRAPH_VERSION` 升为 `single-v3`；其他四种来源的现有测试不改、保持通过
- [ ] `langchain-openai` 写成直接依赖；sql_generation 不导入 querying，架构测试通过
- [ ] 模块文档写明 `agentic` 已实现的部分，并写明失败出口还没有做
- [ ] 全部单元测试（不含集成测试）通过，记录实际命令与结果

## Comments
