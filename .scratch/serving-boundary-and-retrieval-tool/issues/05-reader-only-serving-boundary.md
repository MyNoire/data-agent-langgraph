# 05: 用户端只凭 reader 运行，够不到管理操作

**What to build:** 用户端只有 reader 连接串也能经 tool 检索；用户端代码一旦误导入管理操作，架构测试就失败。知识管理命令和评测照常可用。见 [spec](../spec.md)「实现决定 / 只读配置与导入边界」。

**Blocked by:** 01（检索 tool 的最小成功路径）

**Status:** done

**分工：** Claude 写只读配置、边界检查和集成测试。tool 不改；如果发现必须改 tool，停下交给用户。

**用户故事：** 15、17–22、44

- [x] 只读配置类型只含 reader 连接串和读取所需的超时；打开只读会话和检索只依赖它
- [x] 管理命令和评测沿用现有配置、照常可用；不做“发现 admin 连接串就拒绝启动”
- [x] 集成测试：在专用测试库上只给 reader 连接串，用假 Embedder 和假 Reranker 经 tool 检索成功
- [x] 测试：合成源码里 retrieval 导入构建、导入、校验等管理操作时被报告
- [x] 测试：合成源码里整模块导入 knowledge 的各种写法都被报告，不能绕过按名字的限制
- [x] 测试：合成源码里 HTTP 或 `query` 命令导入 knowledge、evaluation 时被报告
- [x] 现有生产源码通过边界检查
- [x] 文档写明只读配置和静态检查不是进程级隔离，部署时只下发 reader 凭据；面试材料里的状态同步
- [x] 架构测试、全部单元测试和知识库集成测试通过，记录实际命令与结果

## 完成说明（2026-12-01）

全部由 Claude 编写；tool 没有改动。

- 新增只读配置 `KnowledgeReadSettings`：只有 reader 连接串和读取所需的超时（连接、锁等待、语句），环境里有 admin、importer 连接串也不读进来。只读会话、`retrieve_knowledge`、`load_scope_chunks`、`load_table_chunks`、`shared_retriever` 只依赖它。管理面的 `KnowledgeStorageSettings` 是它的子类，多了 admin、importer 连接串，管理命令和评测不用改。没有做"发现 admin 连接串就拒绝启动"。
- 架构测试新增三条规则：retrieval 从 knowledge 只能按名字导入名单里的读取能力（名单写在测试里，15 个名字，与现在的实际导入一致），导入构建、导入、校验或管理配置报 `retrieval-admin-import`；retrieval 用 import / from 整模块导入 knowledge 报 `retrieval-module-import`；HTTP 和 `query` 命令，以及它们经入口内部模块间接导入的代码，导入 knowledge 或 evaluation 报 `user-entry-import`。生产扫描前先确认两个用户入口文件存在，入口改名时测试失败，规则不会悄悄失效。
- 集成测试在专用测试库上只给 reader 连接串，用假 Embedder、假 Reranker 经 tool 检索成功。运行时 context 直接构造，没有经 `start_serving`：测试 Corpus 的结构在内存里构造，没有对应的 SQLite 业务库；启动核对由单元测试覆盖。
- 已知范围：边界检查只看静态 import 语句，`importlib`、`__import__` 这类动态导入查不到；`query` 经 `cli.py` 分发，cli 按命令延迟导入，不在入口规则里。只读配置和静态检查都不是进程级隔离，部署用户端时只下发 reader 连接串。这些写进了 `modules.md`。
- 审查（Standards / Spec 两路）后修正：只读配置取连接串改成可覆盖的 `_dsn`，基类不再用 `getattr` 猜子类字段；补了契约测试（环境里三个连接串都有时，只读配置只拿到 reader 的，要 admin、importer 报 configuration_error）；生产扫描先确认入口存在；删掉"没有 `__init__.py` 的包"这条没有实际场景的识别；文档不再说"任何写法"。

测试：

- `LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false uv run --no-sync pytest tests --ignore=tests/integration -q -p no:cacheprovider` → 666 passed、1 skipped（含架构测试）。
- `LANGCHAIN_TRACING_V2=false LANGSMITH_TRACING=false uv run --no-sync pytest tests/integration -q -p no:cacheprovider` → 120 passed（本机专用测试库 `querypilot_knowledge_test`；没有调用真实模型或检索服务）。
