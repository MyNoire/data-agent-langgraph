# 06: 批准提示词，真实模型试跑

**What to build:** 用户审阅 `agent-v1` 的文本并批准，批准后冻结，这一轮不再修改。然后用真实模型在开发集的少量题上跑一次 `agentic`，只确认管线通畅：模型能调用 tool、能交出 SQL、轨迹指标能记录下来。不看准确率，不据此调参。见 [spec](../spec.md)「实现决定 / 模型与提示词」「对比实验」。

**Blocked by:** 04

**Status:** done

**分工：**

- 用户：审阅并批准提示词；决定何时运行试跑（会调用付费的模型、Embedding 和重排服务）。
- Claude：根据用户意见修改提示词；按用户要求运行试跑，记录配置和产物位置；试跑暴露的管线问题按 `/diagnosing-bugs` 修复。

**用户故事：** 25

- [x] 用户批准 `agent-v1` 的最终文本，批准记录写在本工单的 Comments 里
- [x] 试跑使用开发集中的少量题，记下题号、模型、配置和产物位置
- [x] 试跑中至少有一道题调用了 tool 并交出了能执行的 SQL；若没有，先查清原因再继续
- [x] 试跑暴露的问题（如模型不支持 tool calling、消息格式不兼容）已修复并有对应测试，或记为已知问题并经用户决定
- [x] 不根据试跑的对错修改提示词、上限或检索配置

## Comments

- 2026-12-09 用户批准 `agent-v1` 当前文本，并授权用真实模型、Embedding 和重排服务试跑 `student_club` 开发题 1409、1368。冻结的提示词文本 SHA-256 为 `75a6c3b3b649918863f0c5571afe26223214543b01e81a91954ef7decbba384b`。
- 试跑使用 `gpt-6.1-sol`、`single-v3`、`agentic`，采用 `columns`、hybrid、重排开启、`top_k=10` 和每题最多 5 次检索。各题跑 1 遍，单线程，沿用本地 SQLite 配置的 100 行、3 秒和 262144 字节上限。
- 实际命令为 `uv run --no-sync querypilot eval graph --context-source agentic --cases artifacts/validation/agent-v1-ticket06-2026-12-09/cases.json --retrieval-cases evals/retrieval/retrieval_cases_values.json --repeats 1 --workers 1`，退出码为 0。两道题各成功调用 `search_knowledge` 1 次、调用模型 2 次，均生成并成功执行 SQL。逐题报告和完成事件都记录了调用次数。本次按管线验收，未发现需要修复的问题。
- 运行 ID 为 `32337166a46e4831989a006e57cbf959`。产物在 `artifacts/runs/evaluation/2026-12-08/32337166a46e4831989a006e57cbf959/`，目录日期采用 UTC，实际为新加坡时间 2026-12-09。配置为 `config.json`，事件为 `events.jsonl`，逐题报告为 `private/result.json`。
- 关闭 LangSmith 追踪后运行 `uv run --no-sync pytest tests/test_graph_agentic_source.py tests/test_graph_eval_agentic.py -q --tb=short -p no:cacheprovider`，结果为 `36 passed`。复核了冻结提示词的哈希和两题的完成事件。
