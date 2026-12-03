# 05: --repeats k 和 pass^k

**What to build:** 任何 Context Source 都能在一次评测运行里把同一组配置跑 k 遍，用来量噪声。报告给出每一遍的严格匹配和内容匹配（非冻结和冻结分开）、k 遍的均值和范围，以及非冻结题的 pass^k（k 遍全部匹配的题数，内容匹配和严格匹配各一个）。k=1 时报告形状与现在相同。见 [spec](../spec.md)「实现决定 / 评测」。

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

**分工：** Claude 用 TDD 完成。

**用户故事：** 40–45

- [ ] `run_graph` 和 `eval graph` 新增 `repeats`（默认 1，至少 1，非法值在开始前报错）
- [ ] 同一个运行里按顺序跑 k 遍，每遍的并发与现在相同；出错或中断时的行为与现在一致
- [ ] 测试：逐题记录多一项 `repeat`（从 1 开始），k 遍的记录都保留
- [ ] 测试：报告给出每遍的汇总，以及各项的均值和最小到最大的范围
- [ ] 测试：非冻结题的 pass^k 按内容匹配和严格匹配分别计数；某题在任一遍出错就不算
- [ ] 测试：k=1 时报告除多一项 `repeats: 1` 外与现在相同
- [ ] `export-public` 带上 `repeat`
- [ ] SQL 评测文档写明 `--repeats` 和 pass^k 的含义
- [ ] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## Comments
