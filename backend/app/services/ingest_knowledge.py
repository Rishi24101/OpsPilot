"""CLI for explicitly authorized, tenant-scoped knowledge ingestion."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from uuid import UUID

from app.api.v1.endpoints.knowledge_base import get_knowledge_service
from app.db.session import dispose_db_engine
from app.services.knowledge_base import DOC_TYPES
from app.services.knowledge_processing import EXTENSIONS, MAX_DOCUMENT_BYTES


def main() -> None:
    parser = argparse.ArgumentParser(description="Index one curated document in PostgreSQL and Qdrant")
    parser.add_argument("file", type=Path)
    parser.add_argument("--organization-id", required=True, type=UUID)
    parser.add_argument("--document-id", required=True)
    parser.add_argument("--doc-type", required=True, choices=sorted(DOC_TYPES))
    parser.add_argument("--service", required=True, action="append")
    parser.add_argument("--title", required=True)
    parser.add_argument("--version", default="v1")
    parser.add_argument("--environment", default="all")
    parser.add_argument("--incident-category", default="general")
    args = parser.parse_args()
    if args.file.suffix.lower() not in EXTENSIONS or not args.file.is_file() or args.file.stat().st_size > MAX_DOCUMENT_BYTES:
        parser.error("file must be an existing supported document under 5 MiB")

    async def run() -> int:
        try:
            entry = await get_knowledge_service().ingest_file(
                args.organization_id, args.document_id, str(args.file), args.file.read_bytes(),
                title=args.title, doc_type=args.doc_type, service_names=tuple(args.service),
                version=args.version, environment=args.environment,
                incident_category=args.incident_category,
            )
            return entry.chunk_count
        finally:
            await dispose_db_engine()

    count = asyncio.run(run())
    print(f"Indexed {count} chunks from {args.file.name}.")


if __name__ == "__main__":
    main()
