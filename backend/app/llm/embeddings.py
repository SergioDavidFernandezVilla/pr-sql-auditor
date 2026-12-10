"""Interchangeable provider for dense embeddings."""

from collections.abc import Sequence
from functools import lru_cache
from math import isfinite
from typing import Protocol

from fastembed import TextEmbedding


class Embeddings(Protocol):
    model: str
    dimension: int

    def documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def query(self, text: str) -> list[float]: ...


@lru_cache(maxsize=2)
def _model(name: str, cache_dir: str | None) -> TextEmbedding:
    return TextEmbedding(model_name=name, cache_dir=cache_dir, threads=2)


class FastEmbedProvider:
    def __init__(self, model: str, dimension: int, cache_dir: str | None = None) -> None:
        self.model = model
        self.dimension = dimension
        self.cache_dir = cache_dir

    def documents(self, texts: Sequence[str]) -> list[list[float]]:
        encoder = _model(self.model, self.cache_dir)
        vectors = [_validate(vector.tolist(), self.dimension) for vector in encoder.embed(texts)]
        if len(vectors) != len(texts):
            raise ValueError("The provider returned an unexpected number of embeddings")
        return vectors

    def query(self, text: str) -> list[float]:
        encoder = _model(self.model, self.cache_dir)
        return _validate(next(iter(encoder.query_embed(text))).tolist(), self.dimension)


def _validate(vector: list[float], dimension: int) -> list[float]:
    if len(vector) != dimension or not all(map(isfinite, vector)) or not any(vector):
        raise ValueError(f"Expected a valid dense vector with dimension {dimension}")
    return vector


def vector_literal(vector: list[float]) -> str:
    return f"[{','.join(map(str, vector))}]"
