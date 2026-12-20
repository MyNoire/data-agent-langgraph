"""单图的输入、输出、状态和运行时 context。"""

from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from querypilot.retrieval.api import KnowledgeRetrievalError, KnowledgeScope, RetrievalHit


class QueryInput(TypedDict):
    """图的输入：调用者提供数据库 ID 和自然语言问题。"""

    database_id: str
    question: str


class QueryOutput(TypedDict):
    """图的输出：校验后的 SQL 与只读执行结果。"""

    sql: str
    result: dict[str, Any]


class QueryState(QueryInput):
    """节点之间传递的状态；可选字段由对应节点逐步写入。"""

    schema: NotRequired[str]
    allowed_tables: NotRequired[list[str]]
    generated_sql: NotRequired[str]
    prompt_tokens: NotRequired[int | None]
    completion_tokens: NotRequired[int | None]
    sql: NotRequired[str]
    result: NotRequired[dict[str, Any]]
    table_ddl: NotRequired[dict[str, str]]
    hits: NotRequired[list[RetrievalHit]]
    table_chunks: NotRequired[dict[str, str]]
    # agentic 来源的对话：问题、模型消息和 tool 结果，按 add_messages 追加；系统提示不存在这里。
    messages: NotRequired[Annotated[list[AnyMessage], add_messages]]


RETRYABLE_SEARCH_ERRORS = ("input_error", "no_match")
"""模型改写查询后可能有用的检索失败类别；其余类别与查询写法无关，换词再查也是同样的结果。"""


class AgentLimitError(ValueError):
    """自主检索超出单次请求的调用上限。"""

    def __init__(self, error_type: Literal["retrieval_limit"]):
        super().__init__(error_type)
        self.error_type = error_type


@dataclass(frozen=True)
class SearchOutcome:
    """检索 tool 一次调用交给图的结构化结果；给模型看的文本另外返回，两者说的是同一件事。

    tables 是成功时命中的表，按名次先后，与文本里"命中的表"相同；失败时为空。
    error_type 是失败类别，成功时为 None。reason 是失败说明，同一类别的说明不影响结果比较。
    """

    tables: tuple[str, ...] = ()
    error_type: str | None = None
    reason: str = field(default="", compare=False)

    @property
    def retryable(self) -> bool:
        """失败是否值得模型改写查询后重试：只有 RETRYABLE_SEARCH_ERRORS 里的类别是；成功时为 False。"""
        return self.error_type in RETRYABLE_SEARCH_ERRORS


@dataclass(frozen=True)
class QueryContext:
    """每次调用时传入的运行时 context，不进图状态和输出。

    knowledge_scopes 是"database_id → Knowledge Scope"对照表，knowledge 来源按当前库查表；
    Scope 只是数据，不是授权依据。

    unavailable_databases 是用户端启动时核对未通过的库 → 原因（类别为 knowledge_stale 或
    database_unavailable）；这些库不在 knowledge_scopes 里。
    """

    knowledge_scopes: dict[str, KnowledgeScope]
    unavailable_databases: dict[str, KnowledgeRetrievalError] = field(default_factory=dict)

