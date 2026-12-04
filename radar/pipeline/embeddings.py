"""Embedding để so mức tương đồng giữa trend và hồ sơ doanh nghiệp, và để gom trend thành chủ đề.

Nhà cung cấp (RADAR_EMBEDDINGS):
  local   sentence-transformers chạy ngay trên máy, miễn phí, hiểu tiếng Việt
          (pip install "lct-marketing-radar[local-embeddings]"; lần đầu tải mô hình ~500 MB)
  voyage  Voyage AI (VOYAGE_API_KEY)
  openai  OpenAI (OPENAI_API_KEY)
  lexical không cần gì: so trùng chuỗi ký tự (bỏ dấu). Kém hơn nhưng vẫn chạy được.
  auto    (mặc định) local nếu đã cài, rồi voyage, openai, cuối cùng lexical.

Vector được cache trong data/radar.db, không tính lại cho cùng một đoạn văn bản.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Sequence

import httpx

from radar.settings import Settings
from radar.store import Store
from radar.textnorm import norm_phrase

log = logging.getLogger(__name__)

DEFAULT_MODELS = {
    "local": "paraphrase-multilingual-MiniLM-L12-v2",
    "voyage": "voyage-3.5",
    "openai": "text-embedding-3-small",
    "lexical": "trigram-512",
}


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def lexical_vector(text: str, dims: int = 512) -> list[float]:
    """Túi trigram ký tự (đã bỏ dấu), băm vào `dims` chiều."""
    s = f"  {norm_phrase(text)}  "
    vec = [0.0] * dims
    for i in range(len(s) - 2):
        h = int(hashlib.md5(s[i:i + 3].encode()).hexdigest()[:8], 16)
        vec[h % dims] += 1.0
    for w in norm_phrase(text).split():
        h = int(hashlib.md5(("w:" + w).encode()).hexdigest()[:8], 16)
        vec[h % dims] += 2.0
    return vec


class Embedder:
    def __init__(self, settings: Settings, store: Store):
        self.settings = settings
        self.store = store
        self.provider = self._pick(settings.embedding_provider)
        self.model = settings.embedding_model or DEFAULT_MODELS[self.provider]
        self._local = None

    @property
    def semantic(self) -> bool:
        return self.provider != "lexical"

    def _pick(self, wanted: str) -> str:
        if wanted != "auto":
            return wanted
        try:
            import sentence_transformers  # noqa: F401

            return "local"
        except ImportError:
            pass
        if self.settings.voyage_api_key:
            return "voyage"
        if self.settings.openai_api_key:
            return "openai"
        return "lexical"

    def embed(self, texts: list[str]) -> list[list[float]]:
        keys = [hashlib.sha1(f"{self.provider}:{self.model}:{t}".encode()).hexdigest() for t in texts]
        cached = self.store.get_vectors(keys) if self.provider != "lexical" else {}
        missing = [(k, t) for k, t in zip(keys, texts) if k not in cached]
        if missing:
            try:
                vectors = self._compute([t for _, t in missing])
            except Exception as e:  # noqa: BLE001 - mất mạng/thiếu key → vẫn chạy được bằng lexical
                log.warning("Embedding %s lỗi (%s), tạm dùng so khớp chữ.", self.provider, e)
                self.provider, self.model = "lexical", DEFAULT_MODELS["lexical"]
                return [lexical_vector(t) for t in texts]
            new = {k: v for (k, _), v in zip(missing, vectors)}
            if self.provider != "lexical":
                self.store.put_vectors(new)
            cached.update(new)
        return [cached[k] for k in keys]

    def _compute(self, texts: list[str]) -> list[list[float]]:
        if self.provider == "lexical":
            return [lexical_vector(t) for t in texts]
        if self.provider == "local":
            if self._local is None:
                from sentence_transformers import SentenceTransformer

                self._local = SentenceTransformer(self.model)
            return [list(map(float, v)) for v in self._local.encode(texts, batch_size=32, normalize_embeddings=True)]
        out: list[list[float]] = []
        for i in range(0, len(texts), 96):
            chunk = texts[i:i + 96]
            if self.provider == "voyage":
                res = httpx.post("https://api.voyageai.com/v1/embeddings", timeout=60,
                                 headers={"Authorization": f"Bearer {self.settings.voyage_api_key}"},
                                 json={"input": chunk, "model": self.model})
            elif self.provider == "openai":
                res = httpx.post("https://api.openai.com/v1/embeddings", timeout=60,
                                 headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                                 json={"input": chunk, "model": self.model})
            else:
                raise ValueError(f"Nhà cung cấp embedding không hỗ trợ: {self.provider}")
            res.raise_for_status()
            data = sorted(res.json()["data"], key=lambda d: d["index"])
            out.extend(d["embedding"] for d in data)
        return out


def cluster_topics(labels: list[str], vectors: list[list[float]], weights: list[float], threshold: float) -> list[str | None]:
    """Gom tham lam: mỗi trend vào cụm của trend nặng ký hơn đủ giống nó; tên chủ đề = nhãn ngắn nhất trong cụm.
    Trend đứng một mình không có chủ đề (None)."""
    order = sorted(range(len(labels)), key=lambda i: -weights[i])
    centers: list[int] = []
    assign: dict[int, int] = {}
    for i in order:
        best, best_sim = None, threshold
        for c in centers:
            sim = cosine(vectors[i], vectors[c])
            if sim >= best_sim:
                best, best_sim = c, sim
        if best is None:
            centers.append(i)
            assign[i] = i
        else:
            assign[i] = best
    members: dict[int, list[int]] = {}
    for i, c in assign.items():
        members.setdefault(c, []).append(i)
    # Tên chủ đề: nhãn ngắn nhất trong cụm (thường là từ khoá gốc, vd "bánh kem" thay vì "bánh kem bắp")
    names = {c: min((labels[i].lstrip("#♪ ") for i in m), key=len) for c, m in members.items()}
    return [names[assign[i]] if len(members[assign[i]]) > 1 else None for i in range(len(labels))]
