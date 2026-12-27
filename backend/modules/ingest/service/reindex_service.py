import uuid

from sqlalchemy.orm import Session

from modules.ingest.domain.models import Document, Chunk
from modules.ingest.service.splitter import split_markdown
from modules.ingest.service.embedding_service import generate_chunk_embeddings


async def reindex_document(db: Session, doc_id: str, content: str):
    """重新拆分文档内容、生成向量，并替换原有 chunks。

    安全提示：
    - 仅在全部新 Chunk 向量生成成功后才删除旧 chunks，向量生成失败不改动原有数据；
    - 本函数只执行 flush，不提交事务；由调用方负责鉴权、commit/rollback 与备份；
    - 替换会重新生成 chunk_id，重复调用内容幂等但 ID 不稳定；
    - 离线校验可 monkeypatch generate_chunk_embeddings，避免任何外部请求。
    """

    doc = db.query(Document).filter(
        Document.id == doc_id,
        Document.is_deleted == False,
    ).first()

    if not doc:
        raise ValueError("文档不存在")

    if not content or not content.strip():
        raise ValueError("文档内容不能为空")

    chunks_text = split_markdown(content)

    if not chunks_text:
        raise ValueError("文档切分结果为空，无法重新索引")

    new_chunks = [
        Chunk(
            id=str(uuid.uuid4()),
            document_id=doc_id,
            content=text,
            embedding=None,
            chunk_index=i
        )
        for i, text in enumerate(chunks_text)
    ]

    # 所有新向量生成成功后，才替换旧数据
    await generate_chunk_embeddings(new_chunks)

    db.query(Chunk).filter(
        Chunk.document_id == doc_id
    ).delete(synchronize_session=False)

    db.add_all(new_chunks)
    db.flush()

    return doc