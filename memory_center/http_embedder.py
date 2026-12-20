"""HTTP embedding client shared by live indexing and migration.

Design goals (memory_center integration requirements):
* token-aware chunking of long documents -- no silent truncation, every source
  character is covered by at least one returned chunk;
* hard batch limits on both item count and estimated token count;
* retries with exponential backoff for transient server errors/timeouts;
* configurable connect/read timeouts;
* strict validation that every returned vector has the expected dimension,
  contains finite numbers, and is non-zero (the configured space is 768-d).

The endpoint is llama.cpp's ``/embeddings`` (proven on Megamind); ``/v1/embeddings``
is accepted as a fallback for OpenAI-compatible servers.
"""

from __future__ import annotations

import json
import math
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Iterator, Sequence


class EmbedError(RuntimeError):
    """The embedding server returned unusable data."""


class EmbedUnavailable(EmbedError):
    """Transient/network failure that may recover on a later request."""


@dataclass(frozen=True)
class HttpEmbedConfig:
    base_url: str
    dimensions: int = 768
    timeout: float = 30.0
    batch_size: int = 8
    max_batch_tokens: int = 2500
    document_prefix: str = "search_document: "
    query_prefix: str = "search_query: "
    retries: int = 3
    backoff: float = 0.5
    max_chunk_tokens: int = 1600
    overlap_chars: int = 0

    def __post_init__(self) -> None:
        if self.dimensions <= 0:
            raise ValueError("dimensions must be positive")
        if self.batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if self.max_batch_tokens < 1:
            raise ValueError("max_batch_tokens must be >= 1")
        if self.retries < 0:
            raise ValueError("retries must be >= 0")


def estimate_tokens(text: str) -> int:
    """Cheap conservative token estimate (tokens ~= characters / 4)."""
    return max(1, len(text) // 4)


def split_chunks(
    text: str,
    max_chars: int = 6400,
    overlap_chars: int = 0,
) -> list[tuple[str, int, int]]:
    """Split text into complete chunks.

    Returns ``(chunk_text, char_start, char_end)``. Chunks prefer paragraph
    and sentence boundaries; a long paragraph is split on word boundaries.
    The spans together cover the full input, so no content is silently
    dropped. ``overlap_chars`` repeats a tail of the previous chunk at the
    start of the next one (the next span starts earlier to include it).
    """
    if text is None:
        return []
    text = str(text)
    if not text:
        return []
    max_chars = max(200, int(max_chars))
    overlap_chars = max(0, min(int(overlap_chars), max_chars // 4))

    import re

    boundaries: list[int] = [0]
    for match in re.finditer(r"(?<=[.!?])\s+|\n{2,}", text):
        boundaries.append(match.end())
    boundaries.append(len(text))

    chunks: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            candidate = end
            for boundary in reversed(boundaries):
                if start < boundary <= end:
                    candidate = boundary
                    break
            if candidate - start < max_chars // 8:
                candidate = end
            end = candidate
        chunks.append((text[start:end], start, end))
        if end >= len(text):
            break
        nxt = end
        if overlap_chars:
            nxt = max(end - overlap_chars, start + max_chars // 4)
        start = nxt
    return chunks


def _post_json(
    base_url: str,
    payload: dict[str, Any],
    timeout: float,
    *,
    path: str,
) -> Any:
    url = base_url.rstrip("/") + path
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:2000].decode("utf-8", "replace")
        if exc.code == 404 and path == "/embeddings":
            return _post_json(base_url, payload, timeout, path="/v1/embeddings")
        raise EmbedUnavailable(f"HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EmbedUnavailable(str(exc)) from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise EmbedError(f"invalid JSON response: {body[:500]!r}") from exc


def _extract_vectors(payload: Any, expected_dims: int) -> list[list[float]]:
    """Accept the llama.cpp wrapper and flat OpenAI-style shapes."""
    if isinstance(payload, list):
        raw = payload
    else:
        raw = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw, list) or not raw:
            if isinstance(payload, dict) and "embedding" in payload:
                raw = [{"index": 0, "embedding": payload["embedding"]}]
            else:
                raise EmbedError(
                    f"unexpected response: {str(payload)[:300]!r}"
                )
    vectors: list[list[float]] = []
    for item in raw:
        if isinstance(item, dict):
            emb = item.get("embedding")
            if emb is None and "data" in item:
                emb = item["data"]
            if emb is None:
                raise EmbedError("response item missing embedding")
        else:
            emb = item
        # llama.cpp wraps batch embeddings one level deep: [[...768 floats...]].
        if isinstance(emb, list) and emb and isinstance(emb[0], list):
            emb = emb[0]
        try:
            vec = [float(x) for x in emb]
        except (TypeError, ValueError) as exc:
            raise EmbedError("embedding contains non-numeric values") from exc
        if len(vec) != expected_dims:
            raise EmbedError(
                f"expected {expected_dims}-d vector, got {len(vec)}: {vec[:4]}..."
            )
        if any(not math.isfinite(x) for x in vec):
            raise EmbedError("embedding contains NaN or infinity")
        norm = math.sqrt(sum(x * x for x in vec))
        if norm == 0:
            raise EmbedError("zero embedding vector")
        vectors.append(vec)
    if len(vectors) != len(raw):
        raise EmbedError("response item count mismatch")
    return vectors


class HttpEmbedder:
    """Stateless client for the Megamind llama.cpp /embeddings endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        dimensions: int | None = None,
        timeout: float = 30.0,
        batch_size: int = 8,
        max_batch_tokens: int = 2500,
        document_prefix: str = "search_document: ",
        query_prefix: str = "search_query: ",
        retries: int = 3,
        backoff: float = 0.5,
        max_chunk_tokens: int = 1600,
        overlap_chars: int = 0,
        max_parallel: int = 1,
        logger: Any | None = None,
    ) -> None:
        if not base_url:
            raise ValueError("base_url is required")
        self.base_url = str(base_url).rstrip("/")
        self.dimensions = int(dimensions) if dimensions else None
        self.timeout = max(0.5, float(timeout))
        self.batch_size = max(1, int(batch_size))
        self.max_batch_tokens = max(1, int(max_batch_tokens))
        self.document_prefix = document_prefix
        self.query_prefix = query_prefix
        self.retries = max(0, int(retries))
        self.backoff = max(0.0, float(backoff))
        self.max_chunk_tokens = max(1, int(max_chunk_tokens))
        self.overlap_chars = max(0, int(overlap_chars))
        self.max_parallel = max(1, int(max_parallel))
        self._logger = logger
        self._lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(self.max_parallel)

    # -- public API ---------------------------------------------------------

    def embed_query(self, text: str) -> list[float]:
        """Embed a short query with the query prefix."""
        if not text or not text.strip():
            raise EmbedError("empty query")
        return self.embed_batch([text], prefix=self.query_prefix)[0]

    def embed_document(self, text: str, *, title: str = "none") -> list[float]:
        """Embed one document chunk (already chunked by the caller)."""
        if not text or not text.strip():
            raise EmbedError("empty document")
        return self.embed_batch([text], prefix=self.document_prefix)[0]

    def embed_chunks(
        self,
        text: str,
        *,
        prefix: str | None = None,
        max_chars: int | None = None,
        overlap_chars: int | None = None,
    ) -> list[tuple[str, list[float]]]:
        """Chunk text, embed every chunk, and return (chunk_text, vector).

        This is the shared path for migration and live indexing. It guarantees
        that all source text is represented: the concatenation of the returned
        chunks equals the input (modulo optional overlap).
        """
        if not text or not text.strip():
            raise EmbedError("empty document")
        if max_chars is None:
            max_chars = max(200, int(self.max_chunk_tokens * 4))
        if overlap_chars is None:
            overlap_chars = self.overlap_chars
        pieces = split_chunks(text, max_chars=max_chars, overlap_chars=overlap_chars)
        vectors = self.embed_batch(
            [piece for piece, _start, _end in pieces],
            prefix=prefix or self.document_prefix,
        )
        return [(piece, vec) for (piece, _start, _end), vec in zip(pieces, vectors)]

    def embed_batch(
        self,
        texts: Sequence[str],
        *,
        prefix: str | None = None,
    ) -> list[list[float]]:
        """Embed texts in token-aware batches, retrying transient failures."""
        if not texts:
            return []
        items = [str(text) for text in texts]
        if any(not text.strip() for text in items):
            raise EmbedError("empty text in batch")
        prefix = prefix or self.document_prefix
        results: list[list[float]] = []
        for batch in self._batched(items, prefix):
            results.extend(self._embed_batch_with_retry(batch, prefix))
        if len(results) != len(items):
            raise EmbedError("embedding count mismatch")
        return results

    # -- internals ----------------------------------------------------------

    def _batched(self, items: Sequence[str], prefix: str) -> Iterator[list[str]]:
        batch: list[str] = []
        tokens = 0
        for item in items:
            item_tokens = estimate_tokens(item)
            if batch and (
                len(batch) >= self.batch_size
                or tokens + item_tokens > self.max_batch_tokens
            ):
                yield batch
                batch = []
                tokens = 0
            batch.append(item)
            tokens += item_tokens
        if batch:
            yield batch

    def _embed_batch_with_retry(
        self, batch: Sequence[str], prefix: str
    ) -> list[list[float]]:
        payload = {"input": [prefix + text for text in batch]}
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                with self._semaphore:
                    with self._lock:
                        resp = _post_json(
                            self.base_url,
                            payload,
                            self.timeout,
                            path="/embeddings",
                        )
                vectors = _extract_vectors(resp, self.dimensions or 768)
                if len(vectors) != len(batch):
                    raise EmbedError("response count != request count")
                return vectors
            except EmbedUnavailable as exc:
                last_exc = exc
                if attempt >= self.retries:
                    break
                delay = self.backoff * (2**attempt) + random.uniform(0, 0.15)
                if self._logger:
                    self._logger.debug(
                        "embed retry %d/%d after %.1fs: %s",
                        attempt + 1,
                        self.retries,
                        delay,
                        exc,
                    )
                time.sleep(delay)
            except EmbedError:
                # Deterministic bad request / dimension mismatch: do not loop.
                raise
        raise EmbedUnavailable(f"embedding request failed: {last_exc}")

    def health(self) -> bool:
        """Cheap liveness probe; never raises."""
        try:
            with self._lock:
                _post_json(
                    self.base_url,
                    {"input": ["healthcheck"]},
                    min(5.0, self.timeout),
                    path="/embeddings",
                )
            return True
        except Exception:  # noqa: BLE001
            return False