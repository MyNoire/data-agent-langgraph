# 02: 自主检索主路径

**What to build:** 编译查询图时选 `agentic`：模型开始时只看到问题和 `agent-v1` 系统提示，调用 `search_knowledge` 零次或多次后，用一条不带 tool 调用的消息交出 SQL；去掉代码围栏后照常经过 AST 检查和只读执行，输出仍然只有 `sql` 和 `result`。测试注入按脚本回复的假聊天模型，不调用付费服务。本工单只做正常路径，两个失败出口在 03。见 [spec](../spec.md)「实现决定 / 图」「模型与提示词」。

**Blocked by:** 01

**Status:** done

**分工：**

- Claude：`langchain-openai` 依赖；sql_generation 里按现有配置构建聊天模型、SQL 文本清理（与 `generate_sql` 共用）、`agent-v1` 初稿；图的状态（`messages`）、agent 节点、tools 节点、take_sql 节点；可注入的聊天模型参数。路由函数先一次写一个失败的图级测试并说明它验证什么，然后停下。
- 用户：两个路由函数的最小版本。agent 之后：有 tool 调用去 tools，没有去 take_sql；tools 之后回到 agent。Claude 审查，不代写。

**用户故事：** 1–12、22–24、26

- [x] 测试：模型先调用一次 tool、再交出 SQL，图输出与只读执行的结果一致；tool 收到的库和 Scope 来自系统注入
- [x] 测试：模型一次都不检索直接交出 SQL，也能执行
- [x] 测试：交出的 SQL 带 Markdown 代码围栏时去掉后再检查
- [x] 测试：交出空文本或非 SQL 时以 `SqlRejected` 失败；AST 检查允许这个库的全部表
- [x] 测试：`prompt_tokens`、`completion_tokens` 是各次模型调用之和，有一次缺用量时该项为空
- [x] 测试：Knowledge Scope 不进图状态和输出
- [x] 测试：`agentic` 和 small-to-big 一起使用时编译报 `ValueError`
- [x] 测试：编译 `agentic` 图时同样关闭 LangSmith 追踪
- [x] 聊天模型沿用模型地址、名称、密钥、60 秒超时，温度只在配置了时传入；模型调用失败照常抛出、不重试
- [x] `agent-v1` 初稿按 spec 列的几条写成英文，标为待批准（批准在 06）
- [x] `GRAPH_VERSION` 升为 `single-v3`；其他四种来源的现有测试不改、保持通过
- [x] `langchain-openai` 写成直接依赖；sql_generation 不导入 querying，架构测试通过
- [x] 模块文档写明 `agentic` 已实现的部分，并写明失败出口还没有做
- [x] 工单相关单元测试通过，记录实际命令与结果。全量单元测试在规格全部工单完成后运行

## Comments

2026-12-05 接力进度（Codex）。

- `2157d3f` 已接入 `agentic` 图骨架、可注入的聊天模型和 `agent-v1` 提示词初稿。
- 用 `uv run --no-sync pytest tests/test_graph_agentic_source.py -q -p no:cacheprovider` 复跑现有图级测试（关闭 LangSmith 追踪）。结果为 `1 failed`，假模型首次发出检索调用后，`route_after_agent` 触发预期的 `NotImplementedError`。
- 用 `uv run --no-sync pytest tests --ignore=tests/integration --ignore=tests/test_graph_agentic_source.py -q -p no:cacheprovider` 检查单元测试基线（关闭 LangSmith 追踪）。结果为 `685 passed, 1 skipped`。
- 下一棒由用户实现 `route_after_agent`。最后一条 `AIMessage` 有 tool 调用时去 `tools`，否则去 `take_sql`。`tools → agent` 已通过固定边接通。

2026-12-06 结对完成。

- 用户完成 `route_after_agent`，原检索循环用例恢复通过。补了零检索、围栏、无效 SQL 拒绝、用量、运行时 Scope、配置和追踪的验收测试。
- `take_sql` 与直接生成共用 SQL 围栏清理，汇总各轮用量。聊天客户端显式关闭 SDK 重试，`agent-v1` 以建议的语气提示模型先检索，留待工单 06 批准。
- 关闭 LangSmith 追踪后运行 `uv run --no-sync pytest tests/test_graph_agentic_source.py tests/test_single_graph.py tests/test_graph_context_source.py tests/test_graph_knowledge_source.py tests/test_graph_retrieval_source.py tests/test_graph_small_to_big.py tests/test_retrieval_tool.py tests/test_tracing_off.py tests/contracts/test_sql_generation.py tests/architecture/test_module_boundaries.py -q -p no:cacheprovider`，结果为 `169 passed`。真实模型和全量测试均留待规格约定的阶段。
