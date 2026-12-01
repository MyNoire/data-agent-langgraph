"""用户端启动：读一次 Active Corpus，逐库核对 Schema Version，得到运行时 context，并关闭追踪。"""

from pathlib import Path

import langsmith
from pydantic import BaseModel, ConfigDict, TypeAdapter

from querypilot.databases.api import DatabaseRegistry, RegistryError
from querypilot.retrieval.api import KnowledgeRetrievalError, KnowledgeScope, check_schema_version
from querypilot.runtime.api import Settings

from .models import QueryContext

ACTIVE_CORPUS_PATH = Path("config/active_corpus.json")
"""知识管理员维护的 Active Corpus 配置；相对当前工作目录，与 data_dir 的默认值一致。"""


class _ActiveCorpus(BaseModel):
    """配置里一个库的取值；库名是它的键，所以不在条目里重复。"""

    model_config = ConfigDict(extra="forbid")

    corpus_id: str
    schema_version: str


def _registered_path(registry: DatabaseRegistry, database_id: str) -> Path:
    """按登记找到业务库文件；未登记或文件不可用时为 database_unavailable，消息不含路径。"""
    try:
        return registry.get(database_id)
    except (RegistryError, OSError) as exc:
        raise KnowledgeRetrievalError("database_unavailable", "业务库没有登记或文件不可用") from exc


def start_serving(path: Path = ACTIVE_CORPUS_PATH, settings: Settings | None = None) -> QueryContext:
    """用户端启动时调用一次：读入各库的 Active Corpus，再逐库核对业务库现在的 Schema Version。

    参数:
        path: Active Corpus 配置文件，内容是 database_id → corpus_id + schema_version。
        settings: 运行配置，用它的 data_dir 找到已登记的业务库；没传时按 .env 和环境变量创建。
    返回:
        运行时 context：核对通过的库进 knowledge_scopes；未通过的库只在本次启动中停用，进
        unavailable_databases——结构变了为 knowledge_stale，未登记、文件不可用、提取结构失败（包括含有
        视图）为 database_unavailable。之后配置文件或业务库再变，也不影响这次启动的结果。
    异常:
        KnowledgeRetrievalError: 文件缺失、不可读或不符合格式时为 configuration_error；消息不含文件内容。
    副作用:
        关闭本进程的 LangSmith 追踪；只读配置文件一次；以只读方式打开配置里的每个业务库一次；
        不连接知识库、不调用外部服务。
    """
    # tool 可以不经过查询图使用，而关闭追踪不能指望编译查询图时顺带发生：否则查询文本和知识正文会被上传。
    langsmith.configure(enabled=False)
    try:
        entries = TypeAdapter(dict[str, _ActiveCorpus]).validate_json(path.read_bytes())
        scopes = {database_id: KnowledgeScope(database_id=database_id, **entry.model_dump())
                  for database_id, entry in entries.items()}
    except (OSError, ValueError) as exc:  # pydantic 的 ValidationError 是 ValueError 的子类
        raise KnowledgeRetrievalError("configuration_error", "Active Corpus 配置缺失、不可读或不符合格式") from exc
    registry = DatabaseRegistry((settings or Settings()).data_dir)
    usable, unavailable = {}, {}
    for database_id, scope in scopes.items():
        try:
            check_schema_version(scope, _registered_path(registry, database_id))
        except KnowledgeRetrievalError as exc:
            unavailable[database_id] = exc
        else:
            usable[database_id] = scope
    return QueryContext(knowledge_scopes=usable, unavailable_databases=unavailable)
