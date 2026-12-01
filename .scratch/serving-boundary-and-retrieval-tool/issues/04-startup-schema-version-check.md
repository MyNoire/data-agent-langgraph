# 04: 启动时停用知识过期的库

**What to build:** 用户端启动时逐库核对业务库当前的 Schema Version。核对不通过的库只在本次启动中停用，模型经 tool 得到明确类别，其他库照常。见 [spec](../spec.md)「实现决定 / 启动核对」。

**Blocked by:** 02（检索 tool 的失败契约）

**Status:** done

**分工：** Claude 写结构核对和启动时的停用。tool 沿用 02 的映射；如果发现必须改 tool，停下交给用户。

**用户故事：** 6–10、37、44

- [x] 核对使用与构建相同的算法；retrieval 对上提供核对，业务库位置由 querying 取得后传入，不新增 retrieval → databases 和 querying → knowledge 的依赖
- [x] 测试：结构一致时可用；只改数据时仍可用
- [x] 测试：给一个库加列后，它经 tool 返回 `knowledge_stale`、不重试，且不发起检索；另一个库照常
- [x] 测试：未登记、文件不可用、提取失败、含有视图，各自只停用这个库，经 tool 返回 `database_unavailable`、不重试
- [x] 核对只在启动时做一次，对业务库只读
- [x] 对两个正式库只读核对一次，都与 Active Corpus 一致，记录命令与结果；不调用付费服务
- [x] 文档写明它发现不了运行中的改表和只改数据造成的取值样例过期；面试材料里的状态同步
- [x] 架构测试和全部单元测试（不含集成测试）通过，记录实际命令与结果

## 完成说明（2026-12-01）

结构核对、启动时停用和测试由 Claude 编写；tool 里"停用的库转成失败文本"的 3 行由用户编写（tool 需要改，按分工交给用户），docstring 和注释位置在用户同意后由 Claude 调整。

- knowledge 导出 `schema_version`；retrieval 新增 `check_schema_version(scope, database_path)`，用与构建相同的 `schema_version(extract_catalog(...))` 重算：不一致为 `knowledge_stale`，文件不可用、提取失败（含视图）为 `database_unavailable`，消息是固定文本、不含路径。
- `start_serving(path, settings=None)` 按 `settings.data_dir` 的登记找业务库（未登记、文件不在由 querying 归为 `database_unavailable`），逐库核对一次。通过的库进 `knowledge_scopes`；未通过的只在本次启动中停用，进 `QueryContext.unavailable_databases`（库 → 启动时的 `KnowledgeRetrievalError`），不留在 `knowledge_scopes` 里，所以 tool 即使不查它也只会报 `scope_not_configured`、不会用过期知识检索。
- 用户决定：停用库时不记日志、不另外通知（情况罕见，项目重心是 Agent 技巧）；作为已知限制写进文档。另外，发现不了运行中的改表和只改数据造成的取值样例过期（规格的已知限制）。
- 测试夹具改为在临时数据目录登记两个真实 SQLite 小库，Active Corpus 写它们的真实版本（写成字面量，算法漂移会被发现）。提交配置的测试改为直接读 JSON：启动现在会核对业务库，按默认方式启动会让结果取决于本机是否登记了正式库。
- 已知情况：`registry.json` 本身损坏时整个启动报错，而不是只停用一个库（所有库都找不到，响亮失败比静默运行好）。
- 反向检查：把两处归类改窄后，"文件被删""含视图"两个用例失败；已恢复。
- 审查（Standards / Spec 两路）后修正：tool 的 docstring 补上停用库的类别、注释挪回原位；测试里改临时库的写法抽成 `execute_sql`。没改：`unavailable_databases` 存异常对象而不是两个字符串。

正式库只读核对：在仓库根目录运行 `LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false uv run --no-sync python -c "from querypilot.querying.api import start_serving; c = start_serving(); print(sorted(c.knowledge_scopes), c.unavailable_databases)"` → `['student_club', 'toxicology'] {}`，两库都与 Active Corpus 一致；只读 SQLite，未连知识库、未调用付费服务。

测试：`LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false uv run --no-sync pytest tests --ignore=tests/integration -q -p no:cacheprovider` → 649 passed、1 skipped（含架构测试；`tests/test_retrieval_tool.py` 共 31 个测试）。集成测试没有运行；没有调用真实模型或检索服务。
