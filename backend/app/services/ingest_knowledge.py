"""CLI for explicitly authorized Markdown knowledge ingestion."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from uuid import UUID

from app.api.v1.endpoints.knowledge_base import get_knowledge_service
from app.services.knowledge_base import DOC_TYPES, KnowledgeDocument


def main() -> None:
    parser = argparse.ArgumentParser(description="Index one curated Markdown document in Qdrant")
    parser.add_argument("file", type=Path)
    parser.add_argument("--organization-id", required=True, type=UUID)
    parser.add_argument("--document-id", required=True)
    parser.add_argument("--doc-type", required=True, choices=sorted(DOC_TYPES))
    parser.add_argument("--service", required=True, action="append")
    parser.add_argument("--title", required=True)
    parser.add_argument("--version", default="v1")
    args = parser.parse_args()
    if args.file.suffix.lower() != ".md" or not args.file.is_file():
        parser.error("file must be an existing Markdown document")
    content = args.file.read_text(encoding="utf-8")
    document = KnowledgeDocument(
        organization_id=args.organization_id,
        document_id=args.document_id,
        title=args.title,
        file_path=str(args.file),
        doc_type=args.doc_type,
        service_names=tuple(args.service),
        version=args.version,
        markdown=content,
    )
    count = asyncio.run(get_knowledge_service().ingest(document))
    print(f"Indexed {count} chunks from {args.file.name}.")


if __name__ == "__main__":
    main()
