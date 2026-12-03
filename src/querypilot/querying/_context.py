"""Retrieval Context：检索一次并读出命中各表的表 Chunk，再把 Hit 按所属的表归拢，作为渲染给模型的 Schema 的输入。"""

from collections.abc import Callable
from dataclasses import dataclass

from querypilot.retrieval.api import (
    KnowledgeRetrievalError, KnowledgeScope, RetrievalHit, RetrievalRequest, RetrievalResult, hit_table,
)


RETRIEVAL_TOP_K = 10
"""固定检索每次取的 Hit 数，检索 tool 也用它；固定不变，写进评测报告。"""


@dataclass(frozen=True)
class TableContext:
    """Retrieval Context 里的一张表。

    table 是表名；table_chunk 是这张表的表 Chunk 正文（表用途、记录粒度、全部列名、主键和外键）；
    columns 和 relationships 是归到这张表的列 Hit 与关系 Hit，各自按 rank 升序。
    """

    table: str
    table_chunk: str
    columns: list[RetrievalHit]
    relationships: list[RetrievalHit]


def retrieve_hits(retriever: Callable[[RetrievalRequest], RetrievalResult], request: RetrievalRequest) -> list[RetrievalHit]:
    """检索一次，返回 Hit（按 rank 升序）。

    异常:
        KnowledgeRetrievalError: 没有候选时为 no_match；检索层的其他失败原样抛出。
    """
    result = retriever(request)
    if result.outcome == "no_match":
        raise KnowledgeRetrievalError("no_match", "检索没有命中任何知识")
    return result.hits


def retrieve_with_table_chunks(
    retriever: Callable[[RetrievalRequest], RetrievalResult],
    table_chunk_reader: Callable[[KnowledgeScope, list[str]], dict[str, str]],
    request: RetrievalRequest,
) -> tuple[list[RetrievalHit], dict[str, str]]:
    """固定检索节点和检索 tool 共用的一步：检索一次，再按请求的 Scope 读出命中各表的表 Chunk。

    返回:
        (Hit, 表名 → 表 Chunk 正文)。一张表的多个 Hit 只读一次，表按第一次出现的顺序传给读取函数。
    异常:
        KnowledgeRetrievalError: 没有候选（no_match）；命中的表读不到表 Chunk（knowledge_state_error，
            读取函数按契约略过 Scope 里不存在的表，所以这里检查）；检索层和读取层的其他失败原样抛出。
    """
    hits = retrieve_hits(retriever, request)
    tables = list(dict.fromkeys(hit_table(hit) for hit in hits))
    table_chunks = table_chunk_reader(request.scope, tables)
    if any(table not in table_chunks for table in tables):
        raise KnowledgeRetrievalError("knowledge_state_error", "命中的表缺少表级知识，知识库状态不一致")
    return hits, table_chunks


def table_chunks_of(chunks: list[RetrievalHit]) -> dict[str, str]:
    """从一组 Chunk 里取出表 Chunk：表名 → 正文。"""
    return {chunk.table_name: chunk.content for chunk in chunks if chunk.knowledge_type == "table"}


def expand_to_documents(hits: list[RetrievalHit], chunks: list[RetrievalHit]) -> list[RetrievalHit]:
    """Small-to-Big：把一次检索的 Hit 换成它们所属各表的全部 Chunk。纯函数，不读数据库。

    参数:
        hits: 一次检索的 Hit，按 rank 升序。
        chunks: 同一 Knowledge Scope 的全部 Chunk，按全量读取的顺序。
    返回:
        命中的每张表的全部 Chunk（表、列、关系，按 hit_table 归属）。表按 Hit 第一次出现的顺序排，
        表内保持 chunks 的顺序；rank 从 1 重新连续编号，所以 assemble_context 排出的表序就是检索的表序，
        每张表的内容与全量知识里这张表相同。没被命中的表不出现。
    """
    tables = list(dict.fromkeys(hit_table(hit) for hit in hits))
    by_table = {table: [chunk for chunk in chunks if hit_table(chunk) == table] for table in tables}
    expanded = [chunk for table in tables for chunk in by_table[table]]
    return [chunk.model_copy(update={"rank": rank}) for rank, chunk in enumerate(expanded, 1)]


def assemble_context(hits: list[RetrievalHit], table_chunks: dict[str, str]) -> list[TableContext]:
    """把一组 Hit 组装成 Retrieval Context。纯函数，不读数据库。

    参数:
        hits: 一次检索的 Hit，任意顺序；用 retrieval 的 hit_table 判断每个 Hit 属于哪张表。
        table_chunks: 表名 → 表 Chunk 正文，至少包含每张被命中的表。
    返回:
        每张被命中的表一项，按这张表的 Hit 的最小 rank 升序。
    """
    tables: dict[str, TableContext] = {}
    for hit in sorted(hits, key=lambda hit: hit.rank):
        table_name = hit_table(hit)
        table = tables.setdefault(table_name, TableContext(
            table=table_name, table_chunk=table_chunks[table_name], columns=[], relationships=[]))
        # 表 Hit 不追加：它的正文就是 table_chunk。
        if hit.knowledge_type == "relationship":
            table.relationships.append(hit)
        elif hit.knowledge_type == "column":
            table.columns.append(hit)
    return list(tables.values())