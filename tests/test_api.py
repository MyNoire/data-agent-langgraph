"""从 HTTP 层验证业务用户的接口：健康检查、列库、Schema 与查询错误映射。登记见 test_database_registration。"""

import sqlite3

from fastapi.testclient import TestClient

from querypilot.databases.api import DatabaseRegistry
from querypilot.entrypoints.http import create_app
from querypilot.runtime.api import Settings


def test_health_list_schema_and_query(tmp_path):
    """覆盖健康检查、列库、Schema 查询和 SQL 错误映射；库由管理员事先登记好。

    参数:
        tmp_path: pytest 提供的隔离临时目录。
    返回:
        None；通过断言报告测试结果。
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    path = data_dir / "sample.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE items (id INTEGER, name TEXT)")
        connection.execute("INSERT INTO items VALUES (1, 'a'), (2, 'b')")
    DatabaseRegistry(data_dir).register("sample", path)
    client = TestClient(create_app(Settings(_env_file=None, data_dir=data_dir, max_rows=1,
                                            artifacts_dir=tmp_path / "artifacts")))
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/databases").json() == [{"database_id": "sample", "dialect": "sqlite"}]
    assert client.get("/databases/sample/schema").json()["tables"] == {"items": ["id", "name"]}
    result = client.post("/queries", json={"database_id": "sample", "sql": "SELECT * FROM items"})
    assert result.status_code == 200
    assert result.json()["row_count"] == 1
    assert "LIMIT 1" in result.json()["sql"]
    assert client.post("/queries", json={"database_id": "sample", "sql": "DELETE FROM items"}).status_code == 400
