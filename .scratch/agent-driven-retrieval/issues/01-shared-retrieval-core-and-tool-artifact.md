# 01: 共用检索核心，tool 返回结构化结果

**What to build:** 固定检索节点和 `search_knowledge` 走同一份"检索 → 按表去重 → 读表 Chunk → 组装 → `columns` 渲染"的核心，两边渲染保持逐字相同。tool 同时返回给模型的文本（与现在逐字相同）和给图的结构化结果：成功时是命中的表名（按名次），失败时是类别和能否重试。"能否重试"只在 tool 里定义一次，之后图的路由和评测都读它，不解析文本。行为上对模型和现有调用方没有变化。见 [spec](../spec.md)「实现决定 / tool 与共用核心」。

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

**分工：** Claude 用 TDD 完成（预先重构，不属于结对核心）。

**用户故事：** 19、20、21

- [ ] 固定检索节点和 tool 共用同一份核心；small-to-big 仍只属于固定检索节点
- [ ] 已有的"tool 与 retrieval 来源渲染逐字相同"测试、图和 tool 的现有测试不改、保持通过
- [ ] 测试：成功时结构化结果是命中的表名，顺序与文本里的"命中的表"一致
- [ ] 测试：每一种已归类的失败（停用的库、`scope_not_configured`、`input_error`、`no_match`、检索层的其他类别、`knowledge_state_error`）的结构化结果给出类别和能否重试，只有 `input_error`、`no_match` 可以重试
- [ ] 测试：给模型看的文本与改动前逐字相同
- [ ] 模块文档里 tool 的契约补上结构化结果
- [ ] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## Comments
