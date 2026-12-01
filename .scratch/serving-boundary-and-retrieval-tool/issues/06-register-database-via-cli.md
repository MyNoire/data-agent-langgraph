# 06: 登记数据库从 HTTP 移到 CLI

**What to build:** 知识管理员用 `querypilot data register` 登记数据库，登记后业务用户能经 HTTP 看到它；HTTP 不再提供登记。这是对 HTTP 调用方的破坏性改动。见 [spec](../spec.md)「实现决定 / 登记数据库」。

**Blocked by:** None (can start immediately)

**Status:** done

**分工：** Claude 写。

**用户故事：** 11–14、16、44

- [x] 测试：CLI 登记一个临时 SQLite 后，HTTP 能列出它并读到它的结构
- [x] 测试：沿用登记的全部检查，标识不合法、路径在数据目录外、文件无效、标识已绑定其他文件时都被拒绝，且不改登记表
- [x] 测试：`POST /databases` 不再可用
- [x] 测试：列库、看结构、SQL 查询和健康检查照常工作
- [x] CLI 帮助、README 和架构文档改成新的登记方式；面试材料里的状态同步
- [x] PR 正文写明这是破坏性改动
- [x] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## 完成说明（2026-12-01）

全部由 Claude 编写。用户确认按规格做：管理员以后要在网页上操作时，走单独的、带认证的管理端服务调用同一套管理函数，不复用业务用户的 HTTP；这一句写进了 ADR 0004 的后果。ADR 0004 的状态改为已实现（本功能的最后一张工单）。

- 新增 `querypilot data register --database-id <id> --path <文件>`，直接调用 `DatabaseRegistry.register`，检查与原来相同。成功时 stdout 输出库名、方言和绝对路径；被拒绝（标识不合法、路径在数据目录外、文件无效或不存在、标识已绑定其他文件）时退出码 1，stderr 输出 `registry_rejected` 和原因，登记表不变。没有权限、写登记表失败等其他 I/O 错误不算被拒绝，由 CLI 按异常类别报告。登记不建运行记录。
- 删除 HTTP 的 `POST /databases`（同一路径只剩 GET，返回 405）。这是对 HTTP 调用方的破坏性改动；列库、看结构、查询和健康检查不变。
- README、`modules.md`、`security.md`、路线图、ADR 0004 和面试材料已同步。
- 审查（Standards / Spec 两路）后修正：测试名和 docstring 去掉"不再"这种历史措辞；`register` 不再接受没用的 `--artifacts-dir`；注明 RegistryError 的原因是写死的句子、可以直接给管理员看；文档写明其他 I/O 错误按异常类别报告。

测试：`LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false uv run --no-sync pytest tests --ignore=tests/integration -q -p no:cacheprovider` → 673 passed、1 skipped（含架构测试）。集成测试没有运行（本工单不涉及知识库）。
