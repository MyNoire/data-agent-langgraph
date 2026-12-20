"""统一命令入口；解析阶段不导入知识驱动或执行数据操作。"""

import argparse
import json
import sys
from pathlib import Path

from querypilot.entrypoints._arguments import SafeArgumentParser
from querypilot.runtime.api import RunArtifactError, get_settings


def _artifacts(parser):
    """让运行根选项可出现在命令首尾；子解析器不覆盖已解析值。"""
    parser.add_argument("--artifacts-dir", type=Path, default=argparse.SUPPRESS,
                        help="运行记录根目录，默认读取环境变量或 artifacts")
    return parser


def _positive_int(value: str) -> int:
    """命令行里至少为 1 的整数；不是整数或小于 1 时按参数错误处理。"""
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("必须是至少为 1 的整数")
    return number


KNOWLEDGE_SOURCES = ("knowledge", "retrieval", "agentic")
"""要 --retrieval-cases 的 Context Source；与 querying.api.KNOWLEDGE_SOURCES 相同（有测试比对），这里不导入 querying。"""


class _StoreGraphMethod(argparse.Action):
    """保留检索默认值，同时记录是否显式传了 --method。"""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        namespace.agentic_option_override = True


class _StoreGraphSwitch(argparse.BooleanOptionalAction):
    """记下显式出现的检索开关，即使随后又传了相反的值。"""

    def __call__(self, parser, namespace, values, option_string=None):
        super().__call__(parser, namespace, values, option_string)
        if option_string in ("--no-rerank", "--small-to-big"):
            namespace.agentic_option_override = True


def create_parser() -> argparse.ArgumentParser:
    """构造明确命令的参数树，返回解析器；不读取配置、不产生业务副作用。"""
    parser = _artifacts(SafeArgumentParser(prog="querypilot", description="QueryPilot 查询、知识准备与评测"))
    groups = parser.add_subparsers(dest="group", required=True)
    query = _artifacts(groups.add_parser("query", help="自然语言单图查询"))
    ask = _artifacts(query.add_subparsers(dest="action", required=True).add_parser("ask"))
    ask.add_argument("--database-id", required=True)
    ask.add_argument("--question", required=True)
    ask.set_defaults(command="query.ask")

    evaluation = _artifacts(groups.add_parser("eval", help="评测与显式报告导出"))
    eval_actions = evaluation.add_subparsers(dest="action", required=True)
    for name in ("direct", "graph"):
        command = _artifacts(eval_actions.add_parser(name))
        command.add_argument("--cases", type=Path, default=Path("evals/bird_smoke.json"))
        if name == "direct":
            command.add_argument("--provider", choices=("model", "fixture"), default="model")
            command.add_argument("--evidence-mode", choices=("none", "oracle"), default="none")
        else:
            command.add_argument("--workers", type=_positive_int, default=1, help="同时在跑的题数，至少为 1，默认 1")
            command.add_argument("--repeats", type=_positive_int, default=1, help="同一次运行里完整跑题集的遍数，默认 1")
            # 取值与 querying 的 ContextSource、StructureFormat 相同（有测试比对）；这里不导入 querying，
            # 解析参数时不加载模型和图。
            command.add_argument("--context-source", choices=("schema", "ddl", "knowledge", "retrieval", "agentic"),
                                 default="schema",
                                 help="模型收到的 Schema 来源：schema 为表名和列名（默认），ddl 为建表语句，"
                                      "knowledge 为全部知识，retrieval 用原问题检索，agentic 为模型自己检索"
                                      "（后三种需要 --retrieval-cases）")
            command.add_argument("--structure-format", choices=("columns", "ddl"), default="columns",
                                 help="knowledge / retrieval 来源里表结构的写法：columns 为字段目录、主键、外键"
                                      "（默认），ddl 为建表语句；其他来源忽略")
            command.add_argument("--retrieval-cases", type=Path,
                                 help="检索题集文件，knowledge / retrieval / agentic 从中取各库的 Knowledge Scope")
            command.add_argument("--method", action=_StoreGraphMethod, choices=("lexical", "vector", "hybrid"),
                                 default="hybrid",
                                 help="retrieval 来源的检索方法（默认 hybrid，与查询图相同）；vector 和 hybrid "
                                      "会调用 Embedding 服务，产生费用")
            command.add_argument("--rerank", action=_StoreGraphSwitch, default=True,
                                 help="retrieval 来源检索后是否重排（默认开启，与查询图相同）；会调用 Reranker "
                                      "服务，产生费用")
            command.add_argument("--small-to-big", action=_StoreGraphSwitch, default=False,
                                 help="retrieval 来源把命中的表展开成完整的 Document（全部列的说明和取值、出向的"
                                      "全部关系），选出的表不变（默认关闭）；其他来源上使用时在开始前报错")
        command.set_defaults(command=f"eval.{name}")
    retrieval = _artifacts(eval_actions.add_parser("retrieval", help="对检索题集跑一次检索评测"))
    retrieval.add_argument("--cases", type=Path, required=True)
    retrieval.add_argument("--method", choices=("lexical", "vector", "hybrid"), default="lexical",
                           help="检索方法；vector 和 hybrid 会调用 Embedding 服务，产生费用")
    retrieval.add_argument("--rerank", action="store_true",
                           help="检索后用 Reranker 重排，可与任何 --method 组合；会调用 Reranker 服务，产生费用")
    retrieval.add_argument("--workers", type=_positive_int, default=1, help="同时检索的线程数，至少为 1，默认 1")
    retrieval.set_defaults(command="eval.retrieval")
    cases = _artifacts(eval_actions.add_parser("retrieval-cases", help="从 BIRD 题目和 Corpus 生成检索题集"))
    cases.add_argument("--questions", type=Path, required=True)
    cases.add_argument("--frozen", type=Path, default=Path("evals/bird_final100.json"))
    cases.add_argument("--corpus-dir", type=Path, action="append", required=True)
    cases.add_argument("--output", type=Path, required=True)
    cases.set_defaults(command="eval.retrieval-cases")
    export = _artifacts(eval_actions.add_parser("export-public"))
    export.add_argument("--input", type=Path, required=True)
    export.add_argument("--output", type=Path, required=True)
    export.set_defaults(command="eval.export-public")

    knowledge = _artifacts(groups.add_parser("knowledge", help="开发者知识准备与存储工具"))
    knowledge_groups = knowledge.add_subparsers(dest="knowledge_group", required=True)
    catalog = _artifacts(knowledge_groups.add_parser("catalog"))
    catalog_actions = catalog.add_subparsers(dest="action", required=True)
    extract = _artifacts(catalog_actions.add_parser("extract"))
    extract.add_argument("--database-id", required=True)
    extract.add_argument("--output", type=Path, required=True)
    extract.set_defaults(command="knowledge.catalog.extract")
    values = _artifacts(catalog_actions.add_parser("values", help="从登记的库取每列的取值样例（隐私列跳过）"))
    values.add_argument("--database-id", required=True)
    values.add_argument("--semantic-file", type=Path, required=True)
    values.add_argument("--output", type=Path, required=True)
    values.set_defaults(command="knowledge.catalog.values")
    enrich = _artifacts(catalog_actions.add_parser("enrich"))
    for flag in ("catalog", "description-dir", "output-dir"):
        enrich.add_argument(f"--{flag}", type=Path, required=True)
    enrich.set_defaults(command="knowledge.catalog.enrich")
    curate = _artifacts(catalog_actions.add_parser("curate"))
    for flag in ("base", "source-dir", "plan", "output-dir"):
        curate.add_argument(f"--{flag}", type=Path, required=True)
    curate.set_defaults(command="knowledge.catalog.curate")
    corpus = _artifacts(knowledge_groups.add_parser("corpus"))
    corpus_actions = corpus.add_subparsers(dest="action", required=True)
    for name in ("render", "build"):
        command = _artifacts(corpus_actions.add_parser(name))
        command.add_argument("--curated-dir", dest="curated_dir", type=Path, required=True)
        command.add_argument("--semantic-file", "--semantics", dest="semantic_file", type=Path, required=name == "build")
        command.add_argument("--output-dir", type=Path, required=True)
        if name == "build":
            command.add_argument("--database-id", required=True)
            command.add_argument("--profile-version", default="r1-4-v1")
            command.add_argument("--values-file", type=Path, default=None)
        command.set_defaults(command=f"knowledge.corpus.{name}")
    verify = _artifacts(corpus_actions.add_parser("verify"))
    verify.add_argument("--corpus-dir", type=Path, required=True)
    verify.set_defaults(command="knowledge.corpus.verify")
    store = _artifacts(knowledge_groups.add_parser("store"))
    store_actions = store.add_subparsers(dest="action", required=True)
    for name in ("import", "verify", "bootstrap", "migrate", "check", "prepare-search", "check-search", "embed"):
        command = _artifacts(store_actions.add_parser(name))
        if name in ("import", "verify"):
            command.add_argument("--corpus-dir", type=Path, required=True)
        if name == "embed":
            # 范围用三元组或 Scope 文件二选一，与单条检索命令相同。
            for option in ("--corpus-id", "--database-id", "--schema-version"):
                command.add_argument(option)
            command.add_argument("--scope-file", type=Path)
        command.set_defaults(command=f"knowledge.store.{name}")

    data = _artifacts(groups.add_parser("data", help="登记业务库；BIRD数据准备（不自动下载或重冻结）"))
    data_groups = data.add_subparsers(dest="data_group", required=True)
    register = data_groups.add_parser("register", help="登记数据目录里的一个 SQLite 业务库（管理操作，HTTP 不提供）")
    register.add_argument("--database-id", required=True, help="小写字母开头，只含小写字母、数字和下划线")
    register.add_argument("--path", type=Path, required=True, help="SQLite 文件，必须在数据目录（QUERYPILOT_DATA_DIR）里")
    register.set_defaults(command="data.register")
    bird = _artifacts(data_groups.add_parser("bird"))
    bird_actions = bird.add_subparsers(dest="action", required=True)
    fetch = _artifacts(bird_actions.add_parser("fetch"))
    source = fetch.add_mutually_exclusive_group(required=True)
    source.add_argument("--url")
    source.add_argument("--archive", type=Path)
    fetch.add_argument("--sha256", required=True)
    fetch.add_argument("--dest", type=Path, default=Path("data/bird"))
    fetch.set_defaults(command="data.bird.fetch")
    imports = _artifacts(bird_actions.add_parser("import"))
    imports.add_argument("--root", type=Path, default=Path("data/bird"))
    imports.add_argument("--limit", type=int, default=20)
    imports.add_argument("--manifest", type=Path)
    imports.add_argument("--questions-only", action="store_true")
    imports.add_argument("--output", type=Path, default=Path("evals/bird_smoke.json"))
    imports.set_defaults(command="data.bird.import")
    for name in ("select-final100", "freeze-final100"):
        command = _artifacts(bird_actions.add_parser(name))
        command.add_argument("--source", type=Path, default=Path("data/bird/mini_dev_sqlite-00000-of-00001.json"))
        command.add_argument("--smoke-manifest", type=Path, default=Path("evals/bird_smoke_manifest.json"))
        if name == "freeze-final100":
            command.add_argument("--database-root", type=Path, required=True)
            command.add_argument("--output", type=Path, default=Path("evals/bird_final100_manifest.json"))
        command.set_defaults(command=f"data.bird.{name}")
    prepare = _artifacts(bird_actions.add_parser("prepare-final100"))
    prepare.add_argument("--database-source", type=Path, required=True)
    prepare.add_argument("--manifest", type=Path, default=Path("evals/bird_final100_manifest.json"))
    prepare.set_defaults(command="data.bird.prepare-final100")
    databases = _artifacts(bird_actions.add_parser("select-databases", help="取指定数据库的全部题目，生成 SQL 题集"))
    databases.add_argument("--source", type=Path, default=Path("data/bird/mini_dev_sqlite-00000-of-00001.json"))
    databases.add_argument("--frozen-manifest", type=Path, default=Path("evals/bird_final100_manifest.json"))
    databases.add_argument("--database-id", action="append", required=True)
    databases.add_argument("--output", type=Path, required=True)
    databases.set_defaults(command="data.bird.select-databases")
    return parser


def main(argv: list[str] | None = None) -> int:
    """解析明确命令并调用薄适配，返回0/1/2/3/4；受控错误不打印原异常或argv。

    参数：argv 可供测试传入，None 使用正常进程参数。帮助不会读取知识配置。
    副作用：仅选中命令才导入对应能力、执行已请求动作和建立运行记录。
    """
    parser = create_parser()
    args = parser.parse_args(argv)
    if getattr(args, "context_source", None) in KNOWLEDGE_SOURCES and args.retrieval_cases is None:
        parser.error(f"--context-source {args.context_source} 需要 --retrieval-cases")
    if getattr(args, "context_source", None) == "agentic" and getattr(args, "agentic_option_override", False):
        parser.error("--context-source agentic 不接受 --method、--no-rerank 或 --small-to-big")
    try:
        settings = get_settings()
        if hasattr(args, "artifacts_dir"):
            settings = settings.model_copy(update={"artifacts_dir": args.artifacts_dir})
        if args.group == "query":
            from .commands.query import run
        elif args.group == "eval":
            from .commands.evaluation import run
        elif args.group == "knowledge":
            from .commands.knowledge import run
        elif args.command == "data.register":
            from .commands.register import run
        else:
            from .commands.data import run
        return run(args, settings)
    except RunArtifactError as exc:
        payload = {"error_type": exc.error_type, "run_id": exc.run_id,
                   "operation_outcome": exc.operation_outcome, "artifact_outcome": "failed"}
        if args.command.startswith("knowledge.store."):
            _failure_output({"result_version": "knowledge-operation-error-v1", "outcome": "failed",
                             "import_run_id": exc.run_id, "database_outcome": exc.operation_outcome,
                             **payload})
        _error(payload)
        return 4
    except Exception as exc:
        category = getattr(exc, "error_type", None) or getattr(exc, "error_code", None) or type(exc).__name__
        payload = {"outcome": "failed", "error_type": category}
        if getattr(exc, "error_code", None):
            payload["error_code"] = exc.error_code
        if getattr(exc, "database_outcome", None):
            payload["database_outcome"] = exc.database_outcome
        # 领域异常由项目代码产生受控类别，不把 str(exc) 带入终端。
        if args.command.startswith("knowledge.store."):
            payload["result_version"] = "knowledge-operation-error-v1"
            payload["import_run_id"] = getattr(args, "run_id", None)
            payload["message"] = "知识库操作失败，请按错误类别检查输入或服务"
            payload.setdefault("database_outcome", None)
            if args.action in {"bootstrap", "migrate", "check", "prepare-search", "check-search"}:
                payload["command"] = args.action
            _failure_output(payload)
        _error(payload)
        return getattr(exc, "exit_code", 1)


def _error(payload: dict) -> None:
    """尽力写受控错误JSON；stderr故障不覆盖已经确定的业务退出码。"""
    try:
        print(json.dumps(payload, ensure_ascii=True), file=sys.stderr, flush=True)
    except OSError:
        pass


def _failure_output(payload: dict) -> None:
    """错误回执尽力输出；stdout故障不得覆盖原业务或产物退出码。"""
    try:
        print(json.dumps(payload, ensure_ascii=True), flush=True)
    except OSError:
        pass
