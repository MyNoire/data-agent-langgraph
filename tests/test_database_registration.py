"""知识管理员用 CLI 登记数据库，业务用户经 HTTP 看到它；HTTP 不再提供登记。"""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from querypilot.entrypoints.cli import main
from querypilot.entrypoints.http import create_app
from querypilot.runtime.api import Settings


def _sqlite(path):
    """在 path 建一个只有 items 表的 SQLite 库。"""
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE items (id INTEGER, name TEXT)")
    connection.close()
    return path


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """临时数据目录；工作目录换到临时目录，CLI 不读开发机的 .env。"""
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "data"
    directory.mkdir()
    monkeypatch.setenv("QUERYPILOT_DATA_DIR", str(directory))
    monkeypatch.setenv("QUERYPILOT_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    return directory


def test_a_database_registered_with_the_cli_is_listed_and_readable_over_http(data_dir, capsys):
    """输入：querypilot data register --database-id sample --path <数据目录里的 SQLite>。

    输出：命令成功并输出登记结果；之后 HTTP 列库能看到 sample，也能读到它的结构。
    """
    path = _sqlite(data_dir / "sample.sqlite")

    code = main(["data", "register", "--database-id", "sample", "--path", str(path)])

    assert code == 0
    assert json.loads(capsys.readouterr().out) == {"database_id": "sample", "dialect": "sqlite",
                                                   "path": str(path.resolve())}
    client = TestClient(create_app(Settings(_env_file=None, data_dir=data_dir, artifacts_dir=data_dir.parent / "a")))
    assert client.get("/databases").json() == [{"database_id": "sample", "dialect": "sqlite"}]
    assert client.get("/databases/sample/schema").json()["tables"] == {"items": ["id", "name"]}


@pytest.mark.parametrize("case", ["bad-id", "outside-data-dir", "not-sqlite", "missing-file", "id-bound-to-another-file"])
def test_invalid_registrations_are_rejected_without_changing_the_registry(data_dir, capsys, case):
    """输入：已登记 sample；再登记一个不合法的：标识不合法、路径在数据目录外、文件不是 SQLite、文件不存在、
    sample 换绑另一个文件。

    输出：命令失败（退出码 1），错误输出里有类别 registry_rejected；登记表一个字节都没变。
    """
    registered = _sqlite(data_dir / "sample.sqlite")
    assert main(["data", "register", "--database-id", "sample", "--path", str(registered)]) == 0
    registry = data_dir / "registry.json"
    before = registry.read_bytes()
    other = _sqlite(data_dir / "other.sqlite")
    outside = _sqlite(data_dir.parent / "outside.sqlite")
    not_sqlite = data_dir / "broken.sqlite"
    not_sqlite.write_bytes(b"not a database" * 200)
    database_id, path = {
        "bad-id": ("Bad-Id", other),
        "outside-data-dir": ("outside", outside),
        "not-sqlite": ("broken", not_sqlite),
        "missing-file": ("missing", data_dir / "missing.sqlite"),
        "id-bound-to-another-file": ("sample", other),
    }[case]
    capsys.readouterr()

    code = main(["data", "register", "--database-id", database_id, "--path", str(path)])

    assert code == 1
    assert json.loads(capsys.readouterr().err)["error_type"] == "registry_rejected"
    assert registry.read_bytes() == before


def test_http_no_longer_registers_databases(data_dir):
    """输入：向 HTTP 发 POST /databases，请求体是一个合法的登记。

    输出：接口不存在（405，同一路径只剩 GET 列库），登记表没有生成。
    """
    path = _sqlite(data_dir / "sample.sqlite")
    client = TestClient(create_app(Settings(_env_file=None, data_dir=data_dir, artifacts_dir=data_dir.parent / "a")))

    response = client.post("/databases", json={"database_id": "sample", "path": str(path)})

    assert response.status_code == 405
    assert client.get("/databases").json() == []
