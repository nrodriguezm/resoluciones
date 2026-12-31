"""Local text embeddings: fastembed (ONNX on CPU), no network once the model is cached.

The model is loaded on first use and cached under DATA_DIR/models (gitignored). Vectors are
float32 and L2-normalized, so cosine distance and dot product agree.
"""
import os

import numpy as np

from pipeline.config import settings


def model_cache_dir():
    return settings.DATA_DIR / "models"


def normalize(vectors: np.ndarray) -> np.ndarray:
    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.ndim == 1:
        vectors = vectors.reshape(1, -1)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (vectors / norms).astype(np.float32)


class Embedder:
    """Thin wrapper over fastembed.TextEmbedding. Anything with the same `embed` works in its place."""

    def __init__(self, model_name: str | None = None, threads: int | None = None):
        self.model_name = model_name or settings.EMBEDDING_MODEL
        self.threads = threads or int(os.getenv("RESO_EMBEDDING_THREADS", "0")) or None
        self._model = None

    def _load(self):
        if self._model is None:
            from fastembed import TextEmbedding  # heavy import, only when embedding

            cache_dir = model_cache_dir()
            cache_dir.mkdir(parents=True, exist_ok=True)
            self._model = TextEmbedding(
                self.model_name, cache_dir=str(cache_dir), threads=self.threads
            )
        return self._model

    def embed(self, texts: list[str], batch_size: int = 64) -> np.ndarray:
        """Encode texts into an (n, dim) float32 array of unit vectors."""
        if not texts:
            return np.zeros((0, settings.EMBEDDING_DIM), dtype=np.float32)
        model = self._load()
        vectors = np.stack(list(model.embed(list(texts), batch_size=batch_size)))
        if vectors.shape[1] != settings.EMBEDDING_DIM:
            raise ValueError(
                f"{self.model_name} produces {vectors.shape[1]} dims, "
                f"settings.EMBEDDING_DIM is {settings.EMBEDDING_DIM}"
            )
        return normalize(vectors)


_default: Embedder | None = None


def get_embedder() -> Embedder:
    """Process-wide embedder for the configured model."""
    global _default
    if _default is None or _default.model_name != settings.EMBEDDING_MODEL:
        _default = Embedder()
    return _default
