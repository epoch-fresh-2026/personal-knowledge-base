from sqlalchemy import Column, String, ForeignKey, Boolean
from sqlalchemy.orm import relationship # 👈 必须引入这个
from shared.db import Base
from shared.model_registry import register_model

class Folder(Base):
    __tablename__ = "folders"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    owner_id = Column(String, ForeignKey("users.id"), nullable=True) 
    is_public = Column(Boolean, default=False)
    
    # 👇 加上这一行！建立与 User 表的关联
    owner = relationship("User")

class DocumentFolder(Base):
    __tablename__ = "document_folders"
    document_id = Column(String, ForeignKey("documents.id"), primary_key=True)
    folder_id = Column(String, ForeignKey("folders.id"), primary_key=True)

class FavoriteFolder(Base):
    __tablename__ = "favorite_folders"
    user_id = Column(String, ForeignKey("users.id"), primary_key=True)
    folder_id = Column(String, ForeignKey("folders.id"), primary_key=True)

class Tag(Base):
    __tablename__ = "tags"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False, unique=True)
    pinned = Column(Boolean, default=False, nullable=False)
    # Issue #51：全局共享标签的创建者。历史标签无创建者信息，允许为 NULL。
    creator_id = Column(String, ForeignKey("users.id"), nullable=True)


class DocumentTag(Base):
    __tablename__ = "document_tags"

    document_id = Column(
        String,
        ForeignKey("documents.id"),
        primary_key=True
    )

    tag_id = Column(
        String,
        ForeignKey("tags.id"),
        primary_key=True
    )


# Phase 5：领域模型自登记到底座注册表。
for _model in (Folder, DocumentFolder, FavoriteFolder, Tag, DocumentTag):
    register_model(_model.__name__, _model)
del _model