"""Core abstract interfaces for Evidence OS.

Business logic depends strictly on these protocols so models and indexes can be replaced cleanly.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable
from uuid import UUID


@dataclass(slots=True)
class ModelCapabilityInfo:
    name: str
    digest: str
    size_bytes: int
    capabilities: list[str]
    parameter_size: str | None = None
    quantization_level: str | None = None
    context_length: int | None = None
    is_embedding: bool = False
    is_reranker: bool = False
    is_decision: bool = False
    is_vision: bool = False
    is_chat: bool = False


@dataclass(slots=True)
class ChatMessage:
    role: str  # system | user | assistant
    content: str
    images: list[str] | None = None  # base64 images for vision/OCR


@dataclass(slots=True)
class GenerationChunk:
    token: str
    done: bool = False
    prompt_eval_count: int | None = None
    eval_count: int | None = None
    total_duration_ms: float | None = None


@dataclass(slots=True)
class RetrievedCandidate:
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    section_id: UUID | None
    content: str
    parent_content: str | None
    document_title: str
    heading_path: str
    page_number: int | None
    char_start: int
    char_end: int
    bbox: dict[str, Any] | None
    version_number: int
    effective_date: str | None
    bm25_rank: int | None = None
    bm25_score: float | None = None
    vector_rank: int | None = None
    vector_score: float | None = None
    rrf_score: float = 0.0
    rerank_score: float | None = None
    reranked: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RerankResult:
    index: int
    score: float
    method: str  # "cross_encoder_logprobs" | "decision_systemone" | "rrf_fallback"
    reranked: bool = True


@dataclass(slots=True)
class VerificationVerdict:
    verdict: str  # supported | partially_supported | unsupported | contradicted
    rationale: str
    deterministic_flags: list[str] = field(default_factory=list)
    verifier_model: str = ""


@runtime_checkable
class Embedder(Protocol):
    async def embed_texts(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        ...

    async def embed_query(self, query: str, *, model: str | None = None) -> list[float]:
        ...


@runtime_checkable
class Generator(Protocol):
    async def generate_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        num_ctx: int = 8192,
        temperature: float = 0.1,
    ) -> AsyncIterator[GenerationChunk]:
        ...

    async def generate_structured(
        self,
        messages: list[ChatMessage],
        schema: dict[str, Any],
        *,
        model: str | None = None,
        num_ctx: int = 8192,
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        ...


@runtime_checkable
class Reranker(Protocol):
    async def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        ...


@runtime_checkable
class Verifier(Protocol):
    async def verify_claim(
        self,
        claim: str,
        evidence_text: str,
        *,
        model: str | None = None,
    ) -> VerificationVerdict:
        ...


@runtime_checkable
class LexicalIndex(Protocol):
    async def search_bm25(
        self,
        query: str,
        *,
        workspace_id: UUID,
        permitted_doc_ids: list[UUID] | None,
        document_ids: list[UUID] | None = None,
        limit: int = 40,
    ) -> list[RetrievedCandidate]:
        ...


@runtime_checkable
class VectorIndex(Protocol):
    async def search_vector(
        self,
        query_embedding: list[float],
        *,
        workspace_id: UUID,
        permitted_doc_ids: list[UUID] | None,
        index_version: int,
        document_ids: list[UUID] | None = None,
        limit: int = 40,
    ) -> list[RetrievedCandidate]:
        ...

