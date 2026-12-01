# 03: 服务端配置错误不再伪装成传参错误

**What to build:** 服务端缺配置或缺依赖时，模型经 tool 得到 `configuration_error` 和“不要重试”，而不是被要求修正一个本来正确的参数。见 [spec](../spec.md)「实现决定 / 检索 tool 的契约」。

**Blocked by:** 02（检索 tool 的失败契约）

**Status:** done

**分工：** Claude 写检索层的归类。tool 沿用 02 的映射；如果发现必须改 tool，停下交给用户。

**用户故事：** 35、44

- [x] 测试：分别缺 Embedding 配置、Rerank 配置、reader 连接串时，经 tool 返回 `configuration_error`、不重试
- [x] 测试：缺检索需要的可选依赖时，同样返回 `configuration_error`、不重试
- [x] 以上测试走真实检索代码，不读开发机的环境文件，不联网
- [x] 归类只针对配置和依赖：其他 `ValidationError` 仍按程序错误抛出
- [x] 消息不含查询原文、配置值和连接串
- [x] 批量评测缺配置时仍在第一题之前失败，现有测试不变
- [x] 文档只把本工单做完并测过的能力写成已实现；面试材料里的状态同步
- [x] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## 完成说明（2026-11-28）

由 Claude 完成，tool 的映射没有改动。

- `retrieve_knowledge` 自己创建 Embedder、Reranker 时，配置校验失败或缺 openai SDK 归为 `configuration_error`；只包住创建客户端这一步，其他 `ValidationError` 仍按程序错误抛出（由工单 02 的 tool 测试守住）。配置值写错（不只是缺）也归为这一类。
- 缺 reader 连接串、缺 psycopg 驱动在读取层本来就是 `configuration_error`，这次只补了测试。
- `shared_retriever` 没改：批量评测缺配置时仍在第一题之前抛 `ValidationError`（缺 openai SDK 时为 `ImportError`），现有测试不变。
- 测试经 tool 走真实检索代码，工作目录换到临时目录，不读开发机的 `.env`，服务和知识库都指向本机不监听的端口；5 种情况都返回 `configuration_error`、不要重试，文本不含查询原文、配置值和连接串。反向检查：去掉归类后 3 个用例失败。
- 已知项：创建默认客户端的代码在 `retrieve_knowledge` 和 `shared_retriever` 各有一份，错误语义不同（有意为之，见上）。

测试：`LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false uv run --no-sync pytest tests --ignore=tests/integration -q -p no:cacheprovider` → 642 passed、1 skipped（含架构测试）。集成测试没有运行；没有联网或调用付费服务。
