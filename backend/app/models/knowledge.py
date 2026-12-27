"""Tenant-scoped versioned knowledge catalog; searchable vectors live in Qdrant."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class KnowledgeRecord(Base):
    __tablename__ = "knowledge_records"
    __table_args__ = (
        UniqueConstraint("organization_id", "document_id", "version", name="uq_knowledge_version"),
        Index("ix_knowledge_current", "organization_id", "document_id", "is_current"),
        Index("ix_knowledge_hash", "organization_id", "content_hash"),
        Index("uq_knowledge_active_hash", "organization_id", "content_hash", unique=True, postgresql_where=text("is_current")),
        Index("uq_knowledge_active_document", "organization_id", "document_id", unique=True, postgresql_where=text("is_current")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    document_id: Mapped[str] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(200))
    file_path: Mapped[str] = mapped_column(String(512))
    doc_type: Mapped[str] = mapped_column(String(32))
    service_names: Mapped[str] = mapped_column(Text)
    environment: Mapped[str] = mapped_column(String(64))
    incident_category: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    redacted_content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    is_current: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))
