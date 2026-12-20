# 07: 对比实验与文档

**What to build:** 先把判定规则写进 SQL 评测文档，再在同一天把 ⑤（固定检索）和 `agentic`（自主检索）各跑 3 遍，比较准确率、稳定性、检索次数、token 和耗时，回答"让模型自己决定查什么、查几次，是否比固定查一次更好"。写出结果和非冻结题的失败分析，更新路线图和模块文档。见 [spec](../spec.md)「实现决定 / 对比实验」。

**Blocked by:** 05、06

**Status:** done

**分工：** Codex 运行和撰写。运行会调用付费服务，**等用户明确要求再跑**。

**用户故事：** 46–49

- [x] 运行之前，判定规则写进 SQL 评测文档并提交：非冻结题内容匹配的 3 遍均值相差在 ±3 题以内算打平，超过 3 题才算一方更好；同时报告 token、耗时和 pass^3；看到噪声后不改规则
- [x] 同一天运行两组：⑤ 为 `--context-source retrieval`（hybrid + 重排，`top_k=10`，`columns`），`agentic` 用默认配置；都是 `--repeats 3`、两库 88 题、`retrieval_cases_values.json`、`gpt-6.1-sol`、10000 行 / 20 秒、4 个线程；记下运行 ID、代码版本和产物位置
- [x] 结果表：严格匹配和内容匹配的均值与范围（非冻结 / 冻结分开）、pass^3、检索次数分布、0 次检索、`retrieval_limit`、拿全的时机、过度检索近似、token、P50/P95 耗时
- [x] 按事先定的规则写出结论；打平或变差也照实写
- [x] 失败分析只看非冻结题；不根据结果修改提示词、上限或检索配置
- [x] 路线图的"模型自主检索"移到已完成，写明结论；模块文档和 README 中与本功能有关的状态同步
- [x] 文档区分"测试通过""正式代码已实现""真实模型实验已完成"

## Comments

- 正式运行前已把比较配置、判定门槛和报告口径写入 [SQL 评测](../../../docs/evaluation/sql-evaluation.md#固定检索与自主检索对比)。
- 2026-12-09（新加坡时间）用户授权启动正式对比。两个运行使用代码 `86c7721`。通过进程环境设置 `QUERYPILOT_MODEL_NAME=gpt-6.1-sol`、`QUERYPILOT_MAX_ROWS=10000`、`QUERYPILOT_QUERY_TIMEOUT_MS=20000`、`QUERYPILOT_MAX_RESPONSE_BYTES=262144`，并关闭 LangSmith 追踪。
- 固定检索实际命令为 `uv run --no-sync querypilot eval graph --cases evals/bird_toxicology_student_club.json --retrieval-cases evals/retrieval/retrieval_cases_values.json --workers 4 --repeats 3 --context-source retrieval --method hybrid --rerank --structure-format columns`。自主检索实际命令为 `uv run --no-sync querypilot eval graph --cases evals/bird_toxicology_student_club.json --retrieval-cases evals/retrieval/retrieval_cases_values.json --workers 4 --repeats 3 --context-source agentic`。两组各 264 条，CLI 均以退出码 0 结束。
- 首次启动固定检索时，Docker 的残留运行时套接字让知识库容器不可用。记录到 44 个 `connection_failed` 后中断，尚未请求模型、Embedding 或重排。保留旧套接字目录，重启 Docker 并恢复原有容器。两库只读探测及 `uv run --no-sync querypilot knowledge store check-search` 通过后开始正式记录。
- 结果位于 `artifacts/runs/evaluation/2026-12-09/60a2ab50b63345f48e5ec77ddb2a000d/` 和 `artifacts/runs/evaluation/2026-12-09/23704ca3f8164b168f452dafb19978d7/`。核对了 `config.json`、`events.jsonl` 和 `private/result.json`。实验前后两份题集文件、两份 SQLite 文件、提示词哈希和检索索引指纹一致。
- 正式代码已实现，两组真实模型运行已完成。按预设规则，固定检索的非冻结内容匹配均值 52.33，自主检索为 38.33，相差 14 题。自主检索第三遍遇到集中 HTTP 400，策略在服务稳定时的准确率差异仍待验证。逐题失败分析只检查非冻结题。
- 规格收尾在当前 `uv` 环境运行 `uv run --no-sync pytest tests --ignore=tests/integration -q --tb=short -p no:cacheprovider`，结果为 `736 passed, 1 skipped`。跳过项是当前环境不能创建目录符号链接的测试。此命令覆盖全量单元测试。
- 集成审查同步了模块文档的提示词批准状态，并补记两组客户端复用与重试策略的差异，使调用次数和延迟可以按图层行为解读。
- 集成审查用本地消息解析器复现了一个待结对的路由边界。模型只返回参数 JSON 无法解析的工具调用时，`AIMessage` 只有 `invalid_tool_calls`，`route_after_agent` 会进入 `take_sql`。有效和无效的调用混在一条消息里时，`ToolNode` 只收到有效调用，下一次模型请求仍会带上两个调用 ID。应按规格的结对分工补图级测试，明确反馈和检索额度的行为。本轮模型服务的 HTTP 400 发生在模型回复之前。
- 用本地假响应也复现了 token 用量边界。当响应只报告输入 token 时，ChatOpenAI 会把缺少的输出 token 规范化为 `0`，当前汇总沿用这个值。规格希望缺项为空。正式报告采用实际运行记录里的用量，现有记录无法核实是否遇到了这类部分响应。
- 工程审查确认固定检索报告保存了实际 Embedding Profile、Rerank Profile 和检索版本，自主检索报告只保存策略配置。评测文档已说明这个追溯限制。逐次保存实际 Profile 涉及轨迹契约，需要单独对齐。
- 2026-12-19 收尾复核。提交 `28f5f03` 已修复上述 `invalid_tool_calls` 路由和计数问题。图级回归测试覆盖同一回复同时包含损坏调用和 SQL、混合批次逐个反馈以及超限整批跳过。[模型调用有限重试](../../model-call-retries/spec.md) 的三张工单已完成。两项修复均以本地模拟验证，未重跑付费对比，原实验结论保持不变。
- 用户确认暂缓处理客户端将缺失输出 token 补为零的问题，已写入[评测说明](../../../docs/evaluation/sql-evaluation.md#自主检索评测)。保留现有统计和历史报告。
- 两份规格最终全量单元测试 `uv run --no-sync pytest tests --ignore=tests/integration -q -rs --tb=short -p no:cacheprovider`，771 项通过，1 项因系统不允许创建目录符号链接而跳过。未运行 PostgreSQL 集成测试。
