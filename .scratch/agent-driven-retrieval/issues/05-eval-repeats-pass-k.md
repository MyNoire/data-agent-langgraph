# 05: --repeats k 和 pass^k

**What to build:** 任何 Context Source 都能在一次评测运行里把同一组配置跑 k 遍，用来量噪声。报告给出每一遍的严格匹配和内容匹配（非冻结和冻结分开）、k 遍的均值和范围，以及非冻结题的 pass^k（k 遍全部匹配的题数，内容匹配和严格匹配各一个）。k=1 时报告形状与现在相同。见 [spec](../spec.md)「实现决定 / 评测」。

**Blocked by:** None (can start immediately)

**Status:** done

**分工：** Claude 用 TDD 完成。

**用户故事：** 40–45

- [x] `run_graph` 和 `eval graph` 新增 `repeats`（默认 1，至少 1，非法值在开始前报错）
- [x] 同一个运行里按顺序跑 k 遍，每遍保留既有并发与错误处理行为
- [x] 测试：逐题记录多一项 `repeat`（从 1 开始），k 遍的记录都保留
- [x] 测试：报告给出每遍的汇总，以及各项的均值和最小到最大的范围
- [x] 测试：非冻结题的 pass^k 按内容匹配和严格匹配分别计数，某题在任一遍出错就不算
- [x] 测试：k=1 时报告除多一项 `repeats: 1` 外与现在相同
- [x] `export-public` 带上 `repeat`
- [x] SQL 评测文档写明 `--repeats` 和 pass^k 的含义
- [x] 工单相关单元测试和架构测试通过，记录实际命令与结果。全量单元测试在规格全部工单完成后运行

## Comments

- 图、线程池和运行记录各建一次。主线程当前一遍的任务收齐后才能提交下一遍，逐题记录和子运行 ID 按全局位置生成。
- `pass_k` 按题集位置对齐各遍，分别判断严格匹配和内容匹配。重复题号也各自计分。`repeats=1` 只在报告顶层添加遍数。
- 关闭 LangSmith 追踪后运行 `uv run --no-sync pytest tests/test_graph_eval_repeats.py tests/test_graph_eval.py tests/test_graph_eval_agentic.py tests/test_graph_eval_knowledge.py tests/test_graph_eval_retrieval.py tests/test_eval.py tests/contracts/test_cli.py tests/runtime tests/architecture/test_module_boundaries.py -q --tb=short -p no:cacheprovider`，结果为 `234 passed`。补做 `tests/test_graph_eval_repeats.py`，结果为 `14 passed`。
- 规格审查发现，旧版冻结 100 题缺少逐题 `frozen` 标记。多遍评测在相邻冻结清单的题号与题集顺序完全一致时，在内存里补齐缺失标记，避免冻结题计入 `pass_k`。用本地题集只读核对，冻结集识别出 100 道冻结题，12 题开发集识别出 0 道。
- 工程审查后，调度直接使用当前遍次生成进度事件和逐题记录，并在每遍开始时生成全局位置。回归测试覆盖并发、记录顺序和中断行为。
- 审查修正后重跑上述命令，结果为 `235 passed`。重复评测测试单独运行，结果为 `15 passed`。相关源文件的 mypy 检查报告 11 条既有诊断。
