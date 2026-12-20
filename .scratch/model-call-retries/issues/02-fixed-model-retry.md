# 02 固定检索复用模型重试策略

Status: done
Blocked by: 01

## 要做什么

固定检索拿到上下文后，生成 SQL 遇到同样的暂时性故障时，享有与自主检索相同的恢复机会。一次查询只检索一次。见[规格](../spec.md)用户故事 1、3–5。

## 分工与第一条测试

结对。Codex 通过 `build_query_graph` 写一条失败测试。固定检索成功，生成器首次超时、第二次返回合法 SQL。预期两次输入的上下文相同，检索一次，查询成功。用户把共享策略接入固定检索路径，Codex 负责 SDK 适配与相关回归测试。

## 验收条件

- [x] 首条测试通过。已完成的检索和上下文组装无需重跑，恢复后照常校验和只读执行 SQL。
- [x] 对同一组故障样例，两条路径采用相同的重试判定、退避和尝试上限。覆盖 OpenAI SDK 抛出的特定 400 和普通参数错误。
- [x] 用本地模拟的持续 5xx 响应验证默认固定检索客户端实际只发送 3 次请求，随后抛出最后一次异常。SDK 不在图层重试内再次重试。
- [x] 图外直接评测及其他上下文来源沿用现有调用行为。已有的生成器注入方式、提示词和模型 API 保持不变。

## Comments

- 2026-12-19 结对验收。固定检索遇到连续 503 时，本地拦截到的 HTTP 请求从 9 次降为 3 次，最终抛出第 3 次请求的异常。自定义生成器仍按四参数调用。
- 运行 `uv run --no-sync pytest -q tests/test_graph_retrieval_source.py tests/test_graph_agentic_source.py tests/test_graph_context_source.py tests/test_graph_knowledge_source.py tests/test_graph_small_to_big.py tests/test_graph_eval_retrieval.py tests/test_eval.py::test_model_provider_uses_openai_compatible_client tests/contracts/test_sql_generation.py tests/architecture/test_module_boundaries.py::test_production_module_boundaries --tb=short`，88 项通过。未调用付费服务。全量测试留到工单 03 完成后。
- 审查后让两条路径共用 10 组 HTTP 故障样例，使用同一命令复跑，93 项通过。另用离线脚本把每次抖动固定为 0.25 秒，两条路径请求的等待时长均为 1.25 秒和 2.25 秒。
