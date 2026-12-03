# 01: 共用检索核心，tool 返回结构化结果

**What to build:** 固定检索节点和 `search_knowledge` 走同一份"检索 → 按表去重 → 读表 Chunk → 组装 → `columns` 渲染"的核心，两边渲染保持逐字相同。tool 同时返回给模型的文本（与现在逐字相同）和给图的结构化结果：成功时是命中的表名（按名次），失败时是类别和能否重试。"能否重试"只在 tool 里定义一次，之后图的路由和评测都读它，不解析文本。行为上对模型和现有调用方没有变化。见 [spec](../spec.md)「实现决定 / tool 与共用核心」。

**Blocked by:** None (can start immediately)

**Status:** done

**分工：** Claude 用 TDD 完成（预先重构，不属于结对核心）。

**用户故事：** 19、20、21

- [x] 固定检索节点和 tool 共用同一份核心；small-to-big 仍只属于固定检索节点
- [x] 已有的"tool 与 retrieval 来源渲染逐字相同"测试、图和 tool 的现有测试不改、保持通过
- [x] 测试：成功时结构化结果是命中的表名，顺序与文本里的"命中的表"一致
- [x] 测试：每一种已归类的失败（停用的库、`scope_not_configured`、`input_error`、`no_match`、检索层的其他类别、`knowledge_state_error`）的结构化结果给出类别和能否重试，只有 `input_error`、`no_match` 可以重试
- [x] 测试：给模型看的文本与改动前逐字相同
- [x] 模块文档里 tool 的契约补上结构化结果
- [x] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## Comments

2026-12-03 完成（Claude）。

- 共用核心：`retrieve_hits`（检索一次，没有候选报 `no_match`）和 `retrieve_with_table_chunks`（再读表 Chunk，缺表报 `knowledge_state_error`）。固定检索节点和 tool 都调用它；small-to-big 只用前者。
- tool 改为 content-and-artifact：artifact 是 `SearchOutcome(tables, error_type)`，`retryable` 只看 `RETRYABLE_SEARCH_ERRORS`，给模型的文本的建议也由它决定。框架回的传参错误没有 artifact（03 的路由要按"可以重试"处理）。
- 固定检索节点的一处行为变化：命中的表缺表 Chunk 时，原来在 build_context 里抛 `KeyError`，现在在检索这一步抛 `KnowledgeRetrievalError(knowledge_state_error)`，与 tool 的类别一致；评测里这类题的 `error_type` 从 `KeyError` 变为 `knowledge_state_error`。以往的运行里没有出现过这种情况。
- 测试：`LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false uv run --no-sync pytest tests --ignore=tests/integration -q -p no:cacheprovider` → 685 passed、1 skipped（含架构测试）。集成测试没有运行（本工单不改知识库读取）。
