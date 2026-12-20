"""SQL 生成的明确公开入口。"""

from typing import Callable
from querypilot.runtime.api import Settings
from ._agent import AGENT_PROMPT_VERSION, AGENT_SYSTEM_PROMPT, build_chat_model, total_chat_tokens
from ._errors import is_retryable_model_error
from ._model import PROMPT_VERSION, GeneratedSql, direct_prompt, generate_sql, strip_sql_fence

# 输入：问题、Schema 文本、evidence、运行配置；输出：候选 SQL 和 token 用量。
SqlGenerator = Callable[[str, str, str, Settings], GeneratedSql]
__all__ = ["PROMPT_VERSION", "direct_prompt", "generate_sql", "GeneratedSql", "SqlGenerator", "strip_sql_fence",
           "AGENT_PROMPT_VERSION", "AGENT_SYSTEM_PROMPT", "build_chat_model", "total_chat_tokens",
           "is_retryable_model_error"]
