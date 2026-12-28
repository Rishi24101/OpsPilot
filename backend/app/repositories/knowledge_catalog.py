"""Versioned document metadata adapters. Production always uses PostgreSQL."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.db.session import get_session_factory, set_tenant_context
from app.models.knowledge import KnowledgeRecord


@dataclass(frozen=True)
class CatalogEntry:
    organization_id: UUID
    document_id: str
    version: str
    title: str
    file_path: str
    doc_type: str
    service_names: tuple[str, ...]
    environment: str
    incident_category: str
    content_hash: str
    redacted_content: str
    status: str = "pending"
    chunk_count: int = 0
    is_current: bool = True
    created_at: str = ""
    indexed_at: str | None = None
    error: str | None = None


class KnowledgeCatalog(Protocol):
    async def get(self, org: UUID, document_id: str, version: str | None = None) -> CatalogEntry | None: ...
    async def by_hash(self, org: UUID, digest: str) -> CatalogEntry | None: ...
    async def list(self, org: UUID, *, limit: int = 100) -> list[CatalogEntry]: ...
    async def save(self, entry: CatalogEntry) -> None: ...
    async def mark(self, org: UUID, document_id: str, version: str, status: str, count: int = 0, error: str | None = None) -> None: ...
    async def delete(self, org: UUID, document_id: str) -> None: ...


def _from_record(row: KnowledgeRecord) -> CatalogEntry:
    return CatalogEntry(
        row.organization_id, row.document_id, row.version, row.title, row.file_path,
        row.doc_type, tuple(row.service_names.split("\n")), row.environment,
        row.incident_category, row.content_hash, row.redacted_content, row.status,
        row.chunk_count, row.is_current, row.created_at.isoformat(),
        row.indexed_at.isoformat() if row.indexed_at else None, row.error,
    )


class InMemoryKnowledgeCatalog:
    def __init__(self) -> None:
        self.entries: dict[tuple[UUID, str, str], CatalogEntry] = {}

    async def get(self, org: UUID, document_id: str, version: str | None = None) -> CatalogEntry | None:
        rows = [row for (tenant, doc, ver), row in self.entries.items() if tenant == org and doc == document_id and (ver == version if version else row.is_current)]
        return rows[0] if rows else None

    async def by_hash(self, org: UUID, digest: str) -> CatalogEntry | None:
        return next((row for row in self.entries.values() if row.organization_id == org and row.content_hash == digest and row.is_current), None)

    async def list(self, org: UUID, *, limit: int = 100) -> list[CatalogEntry]:
        return [row for row in self.entries.values() if row.organization_id == org and row.is_current][:limit]

    async def save(self, entry: CatalogEntry) -> None:
        key = (entry.organization_id, entry.document_id, entry.version)
        if key in self.entries:
            raise ValueError("Document version already exists.")
        for old_key, old in list(self.entries.items()):
            if old.organization_id == entry.organization_id and old.document_id == entry.document_id:
                self.entries[old_key] = replace(old, is_current=False)
        self.entries[key] = replace(entry, created_at=datetime.now(UTC).isoformat())

    async def mark(self, org: UUID, document_id: str, version: str, status: str, count: int = 0, error: str | None = None) -> None:
        key = (org, document_id, version)
        self.entries[key] = replace(self.entries[key], status=status, chunk_count=count, indexed_at=datetime.now(UTC).isoformat() if status == "indexed" else None, error=error)

    async def delete(self, org: UUID, document_id: str) -> None:
        self.entries = {key: row for key, row in self.entries.items() if not (key[0] == org and key[1] == document_id)}


class PostgresKnowledgeCatalog:
    """Each operation sets the transaction-local tenant context before touching rows."""

    async def get(self, org: UUID, document_id: str, version: str | None = None) -> CatalogEntry | None:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            query = select(KnowledgeRecord).where(KnowledgeRecord.organization_id == org, KnowledgeRecord.document_id == document_id)
            query = query.where(KnowledgeRecord.version == version) if version else query.where(KnowledgeRecord.is_current.is_(True))
            row = await session.scalar(query)
            return _from_record(row) if row else None

    async def by_hash(self, org: UUID, digest: str) -> CatalogEntry | None:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            row = await session.scalar(select(KnowledgeRecord).where(KnowledgeRecord.organization_id == org, KnowledgeRecord.content_hash == digest, KnowledgeRecord.is_current.is_(True)))
            return _from_record(row) if row else None

    async def list(self, org: UUID, *, limit: int = 100) -> list[CatalogEntry]:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            rows = await session.scalars(select(KnowledgeRecord).where(KnowledgeRecord.organization_id == org, KnowledgeRecord.is_current.is_(True)).order_by(KnowledgeRecord.created_at.desc()).limit(limit))
            return [_from_record(row) for row in rows]

    async def save(self, entry: CatalogEntry) -> None:
        try:
            async with get_session_factory()() as session, session.begin():
                await set_tenant_context(session, entry.organization_id)
                existing = await session.scalar(select(KnowledgeRecord).where(KnowledgeRecord.organization_id == entry.organization_id, KnowledgeRecord.document_id == entry.document_id, KnowledgeRecord.version == entry.version))
                if existing:
                    raise ValueError("Document version already exists.")
                await session.execute(update(KnowledgeRecord).where(KnowledgeRecord.organization_id == entry.organization_id, KnowledgeRecord.document_id == entry.document_id, KnowledgeRecord.is_current.is_(True)).values(is_current=False))
                session.add(KnowledgeRecord(
                    organization_id=entry.organization_id, document_id=entry.document_id, version=entry.version,
                    title=entry.title, file_path=entry.file_path, doc_type=entry.doc_type,
                    service_names="\n".join(entry.service_names), environment=entry.environment,
                    incident_category=entry.incident_category, content_hash=entry.content_hash,
                    redacted_content=entry.redacted_content, status=entry.status, chunk_count=0,
                    is_current=True,
                ))
        except IntegrityError as exc:
            raise ValueError("Duplicate active document content or version.") from exc

    async def mark(self, org: UUID, document_id: str, version: str, status: str, count: int = 0, error: str | None = None) -> None:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            await session.execute(update(KnowledgeRecord).where(KnowledgeRecord.organization_id == org, KnowledgeRecord.document_id == document_id, KnowledgeRecord.version == version).values(status=status, chunk_count=count, indexed_at=datetime.now(UTC) if status == "indexed" else None, error=error))

    async def delete(self, org: UUID, document_id: str) -> None:
        from sqlalchemy import delete
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            await session.execute(delete(KnowledgeRecord).where(KnowledgeRecord.organization_id == org, KnowledgeRecord.document_id == document_id))
