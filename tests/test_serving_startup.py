"""用临时配置文件和临时登记的 SQLite 库验证用户端启动：读一次 Active Corpus，得到各库的 Knowledge Scope。"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import langsmith
import pytest
from langsmith.utils import get_env_var, tracing_is_enabled

from querypilot.databases.api import DatabaseRegistry
from querypilot.querying.api import QueryContext, start_serving
from querypilot.retrieval.api import KnowledgeRetrievalError, KnowledgeScope
from querypilot.runtime.api import Settings

SHOP_DDL = ("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT)",
            "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers (id), total REAL)")
CLUB_DDL = ("CREATE TABLE member (id INTEGER PRIMARY KEY, name TEXT)",)
# schema_version 是上面两份结构按构建算法算出的值，抄成字面量：算法或结构一变，这里就对不上。
SHOP_SCOPE = KnowledgeScope(corpus_id="a" * 64, database_id="shop",
                            schema_version="5d240f20b3f71bc7ce807518ff9d759f36bd125a7556c3e9eca46f2531ea1b0a")
CLUB_SCOPE = KnowledgeScope(corpus_id="c" * 64, database_id="club",
                            schema_version="475992fbde08f855dd54b9b1db45e7532f0482d74a85ab1895ba58d2868a8d3f")
SHOP = {"corpus_id": SHOP_SCOPE.corpus_id, "schema_version": SHOP_SCOPE.schema_version}
CLUB = {"corpus_id": CLUB_SCOPE.corpus_id, "schema_version": CLUB_SCOPE.schema_version}


def execute_sql(database: Path, *statements: str) -> None:
    """在临时 SQLite 库里执行几条语句并提交；不存在时新建。"""
    with sqlite3.connect(database) as connection:
        for statement in statements:
            connection.execute(statement)
    connection.close()


def prepare_serving(tmp_path: Path) -> tuple[Path, Settings]:
    """准备一次用户端启动：临时数据目录里登记 shop 和 club 两个 SQLite 库，Active Corpus 与它们的结构一致。

    配置里 club 在前、shop 在后，所以"取第一个库"的写法拿不到 shop。
    返回：配置文件路径，和指向临时数据目录、不读 .env 的 Settings。
    """
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    registry = DatabaseRegistry(settings.data_dir)
    for database_id, ddl in (("club", CLUB_DDL), ("shop", SHOP_DDL)):
        path = settings.data_dir / f"{database_id}.db"
        execute_sql(path, *ddl)
        registry.register(database_id, path)
    config = tmp_path / "active_corpus.json"
    config.write_text(json.dumps({"club": CLUB, "shop": SHOP}), encoding="utf-8")
    return config, settings


def test_startup_reads_the_active_corpus_once_into_the_runtime_context(tmp_path):
    """输入：配置里有 shop 和 club 两个库；启动后把文件改成空对照表。

    输出：运行时 context 是启动那一刻两个库各自的 Knowledge Scope，不随文件变化。
    """
    path, settings = prepare_serving(tmp_path)

    context = start_serving(path, settings)
    path.write_text("{}", encoding="utf-8")

    assert context == QueryContext(knowledge_scopes={"shop": SHOP_SCOPE, "club": CLUB_SCOPE})


@pytest.mark.parametrize("content", [
    None,
    "directory",
    b"{not json",
    bytes([0xff, 0xfe, 0x00]),
    b"[]",
    b'{"shop": "latest"}',
    json.dumps({"shop": {"corpus_id": "a" * 64}}).encode(),
    json.dumps({"shop": {**SHOP, "corpus_id": "latest"}}).encode(),
    json.dumps({"shop": {**SHOP, "top_k": 99}}).encode(),
    json.dumps({"shop": {**SHOP, "database_id": "club"}}).encode(),
], ids=["missing", "unreadable", "not_json", "not_utf8", "not_a_mapping", "entry_not_a_mapping", "missing_field",
        "invalid_id", "unknown_field", "database_id_inside_entry"])
def test_startup_fails_when_the_active_corpus_is_missing_or_malformed(tmp_path, content):
    """输入：配置文件缺失、不可读（路径是个目录）或内容不符合格式。

    输出：启动以 configuration_error 失败，不会变成"所有库都没有知识"继续运行。
    """
    path = tmp_path / "active_corpus.json"
    if content == "directory":
        path.mkdir()
    elif content is not None:
        path.write_bytes(content)

    with pytest.raises(KnowledgeRetrievalError) as caught:
        start_serving(path, Settings(_env_file=None, data_dir=tmp_path / "data"))

    assert caught.value.error_type == "configuration_error"


def test_the_committed_active_corpus_is_the_two_corpora_with_value_samples():
    """输入：仓库里提交的 Active Corpus 配置。

    输出：toxicology 和 student_club 两个库，各自是带取值样例的那份 Corpus（期望值抄自规格）。
    只读配置文件本身：业务库是否在本机登记、结构是否一致，不影响这里。
    """
    config = json.loads((Path(__file__).resolve().parents[1] / "config" / "active_corpus.json").read_text("utf-8"))

    assert {name: (entry["corpus_id"], entry["schema_version"]) for name, entry in config.items()} == {
        "toxicology": ("50c156f8700b7312ea4391384c2a4f7cc64e750e6457edd7815463e08560a768",
                       "45b2e99ae191cbcde4fa377e702dcd498c98abaf0f7193565861601d653ba799"),
        "student_club": ("748167d2fce64e4575d9de96495a4ed0ac1b8c2bbdd1b3dd07f873751b3092b7",
                         "20441054b528d9e52458069d101e8290f2698b873886d66f2e7a9a52803fe6c1"),
    }


def test_startup_turns_langsmith_tracing_off_without_building_a_query_graph(tmp_path, monkeypatch):
    """输入：环境变量打开追踪，只做用户端启动，不编译查询图。

    输出：启动前追踪是开的（确认环境变量确实生效）；启动后主线程和工作线程里都是关的——ToolNode 在
    工作线程里执行 tool。
    """
    path, settings = prepare_serving(tmp_path)
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    get_env_var.cache_clear()            # langsmith 缓存了环境变量的读取结果
    langsmith.configure(enabled=None)    # 回到"按环境变量决定"
    try:
        assert tracing_is_enabled() is True

        start_serving(path, settings)

        assert tracing_is_enabled() is False
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(tracing_is_enabled).result() is False
    finally:
        langsmith.configure(enabled=False)
        get_env_var.cache_clear()
