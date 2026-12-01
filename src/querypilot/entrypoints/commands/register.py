"""querypilot data register：知识管理员登记业务库。业务用户的 HTTP 不提供登记。"""

import json
import sys

from querypilot.databases.api import DatabaseRegistry, RegistryError


def run(args, settings) -> int:
    """登记 args.path 指向的 SQLite 文件，沿用 DatabaseRegistry 的全部检查。

    参数：args.database_id、args.path；settings.data_dir 是允许登记的数据目录。
    返回：0 表示登记成功，stdout 输出库名、方言和文件的绝对路径；1 表示被拒绝，stderr 输出
        类别 registry_rejected 和原因（标识不合法、路径在数据目录外、文件无效或不存在、标识已绑定其他文件）。
    副作用：成功时写数据目录里的 registry.json；被拒绝时不改它。
    """
    try:
        path = DatabaseRegistry(settings.data_dir).register(args.database_id, args.path)
    except RegistryError as exc:
        reason = str(exc)
    except FileNotFoundError:
        reason = "SQLite file does not exist"
    else:
        print(json.dumps({"database_id": args.database_id, "dialect": "sqlite", "path": str(path)}))
        return 0
    print(json.dumps({"outcome": "failed", "error_type": "registry_rejected", "message": reason}), file=sys.stderr)
    return 1
