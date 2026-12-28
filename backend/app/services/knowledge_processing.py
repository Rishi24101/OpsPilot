"""Bounded, safe document decoding and structure-aware text splitting."""

from __future__ import annotations

import hashlib
import json
import re
from io import BytesIO
from pathlib import PurePath
from typing import Any

import yaml  # type: ignore[import-untyped]
from pypdf import PdfReader

from app.services.model_provider import redact

MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
EXTENSIONS = frozenset({".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".pdf"})
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n{2,}")


class NoAliasSafeLoader(yaml.SafeLoader):
    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise ValueError("YAML aliases are unsupported in knowledge documents.")
        return super().compose_node(parent, index)


def safe_yaml(value: str) -> Any:
    try:
        return yaml.load(value, Loader=NoAliasSafeLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError("YAML document is invalid or too deeply nested.") from exc


def decode_document(filename: str, data: bytes) -> tuple[str, str, dict[str, Any]]:
    """Return redacted searchable text, original content hash and safe metadata."""
    extension = PurePath(filename).suffix.lower()
    if extension not in EXTENSIONS or not data or len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError("Unsupported, empty or oversized knowledge document.")
    digest = hashlib.sha256(data).hexdigest()
    metadata: dict[str, Any] = {"filename": PurePath(filename).name, "format": extension}
    if extension == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF file signature.")
        try:
            reader = PdfReader(BytesIO(data), strict=True)
            if reader.is_encrypted or len(reader.pages) > 100:
                raise ValueError("Encrypted or oversized PDF is unsupported.")
            text = "\n\n".join(f"## Page {index}\n{page.extract_text() or ''}" for index, page in enumerate(reader.pages, 1))
            metadata["pages"] = len(reader.pages)
            if reader.metadata and reader.metadata.title:
                metadata["title"] = redact(str(reader.metadata.title)[:200])
        except Exception as exc:
            raise ValueError("PDF could not be parsed safely.") from exc
    else:
        text = data.decode("utf-8-sig", errors="strict")
        if extension in {".md", ".markdown"} and text.startswith("---\n"):
            front, separator, body = text[4:].partition("\n---\n")
            if separator:
                details = safe_yaml(front)
                if not isinstance(details, dict):
                    raise ValueError("Markdown frontmatter must be a mapping.")
                metadata.update({key: redact(str(details[key])[:200]) for key in ("title", "service", "environment", "category") if isinstance(details.get(key), (str, int))})
                text = body
        if extension in {".json", ".yaml", ".yml"}:
            try:
                parsed = json.loads(text) if extension == ".json" else safe_yaml(text)
            except (ValueError, RecursionError) as exc:
                raise ValueError("Structured knowledge is invalid.") from exc
            if not isinstance(parsed, (dict, list)):
                raise ValueError("Structured knowledge must contain an object or list.")
            if isinstance(parsed, dict):
                metadata.update({key: redact(str(parsed[key])[:200]) for key in ("title", "service", "environment", "category") if isinstance(parsed.get(key), (str, int))})
            try:
                text = json.dumps(parsed, ensure_ascii=False, indent=2, default=str)
            except (TypeError, ValueError) as exc:
                raise ValueError("Structured knowledge cannot be serialized safely.") from exc
    if not text.strip() or len(text) > 2_000_000:
        raise ValueError("Document has no bounded, extractable text.")
    return redact(text), digest, metadata


def split_structure(text: str, *, max_words: int = 512, overlap: int = 64) -> list[tuple[str, str]]:
    """Keep headings and paragraph boundaries when possible; cap oversized sections."""
    if not 0 <= overlap < max_words or max_words > 2048:
        raise ValueError("Invalid chunk size or overlap.")
    sections: list[tuple[str, str]] = []
    headings: list[str] = []
    lines: list[str] = []

    def flush() -> None:
        if " ".join(lines).strip():
            sections.append((" > ".join(headings), "\n".join(lines).strip()))
        lines.clear()

    for line in text.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            flush()
            headings[:] = headings[: len(match.group(1)) - 1] + [match.group(2)]
        else:
            lines.append(line)
    flush()
    output: list[tuple[str, str]] = []
    for heading, body in sections:
        sentences = [part.strip() for part in SENTENCE.split(body) if part.strip()]
        current: list[str] = []
        for sentence in sentences:
            words = sentence.split()
            if current and len(current) + len(words) > max_words:
                output.append((heading, " ".join(current)))
                carry = min(overlap, max_words - len(words)) if len(words) < max_words else 0
                current = current[-carry:] if carry else []
            if len(words) > max_words:
                for start in range(0, len(words), max_words - overlap):
                    window = words[start:start + max_words]
                    if window:
                        output.append((heading, " ".join(window)))
                    if start + max_words >= len(words):
                        break
                current = []
            else:
                current.extend(words)
        if current:
            output.append((heading, " ".join(current)))
    return output
