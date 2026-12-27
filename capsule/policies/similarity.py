"""Turning text into vectors, so passages can be found by more than their exact words."""

import hashlib
import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any, Protocol


class Embedder(Protocol):
    @property
    def name(self) -> str: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class WordHashes:
    """Compares pieces of words. Needs no download, but does not know synonyms."""

    name = "word-hashes-1"
    size = 512

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]

    def _one(self, text: str) -> list[float]:
        pieces: Counter[str] = Counter()
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            padded = f"<{word}>"
            pieces[padded] += 2
            pieces.update(padded[i : i + 4] for i in range(len(padded) - 3))
        vector = [0.0] * self.size
        for piece, count in pieces.items():
            number = int.from_bytes(hashlib.blake2b(piece.encode(), digest_size=8).digest())
            sign = 1 if number & 1 else -1
            vector[(number >> 1) % self.size] += sign * (1 + math.log(count))
        length = math.sqrt(sum(x * x for x in vector)) or 1.0
        return [round(x / length, 6) for x in vector]


class LocalModel:
    """A small embedding model that runs on this machine. Install the `search` extra."""

    def __init__(self, name: str) -> None:
        from fastembed import TextEmbedding

        self.name = name
        self._model: Any = TextEmbedding(name)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[float(x) for x in vector] for vector in self._model.embed(list(texts))]


def open_embedder(name: str) -> Embedder:
    return WordHashes() if name in ("", WordHashes.name) else LocalModel(name)
