"""
RAG knowledge base (ROADMAP Phase 7, RFC-001 OPT-8).

A ChromaDB-backed vector store with pluggable embeddings that lets agents
retrieve only the chunks relevant to their task instead of re-reading full
documents. Namespaces separate knowledge kinds ("global" docs, "past_projects"
memory, per-project context); per-agent retrieval budgets live in config
(rag.budgets).

Every optional dependency (chromadb, langchain_text_splitters,
langchain_community, langchain_openai, pypdf) is imported lazily, so this
module imports — and the whole test suite runs — without any of them
installed. When something is missing, get_knowledge_base() returns None and
callers silently skip retrieval; ingest.py surfaces unavailable_reason.
"""
import hashlib
import html
import ipaddress
import os
import re
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import requests

from config import Settings, get_settings

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_NAMESPACE       = "global"
PAST_PROJECTS_NAMESPACE = "past_projects"
PROJECT_BUDGET_KEY      = "project"     # budgets key mapped to the run's namespace

DEFAULT_PERSIST_DIR = ".chroma"
DEFAULT_EMBEDDING   = "ollama/nomic-embed-text"
DEFAULT_CHUNK = {
    "code_size": 1000, "code_overlap": 100,
    "prose_size": 1600, "prose_overlap": 200,
}

COLLECTION_PREFIX = "ns_"
CHROMA_NAME_MIN   = 3
CHROMA_NAME_MAX   = 63
NS_DIGEST_LEN     = 8           # hex chars appended when sanitisation is lossy

ID_HASH_LEN = 32                # hex chars of sha256 kept as chunk id

OLLAMA_PROBE_TIMEOUT_S = 2
OLLAMA_EMBED_TIMEOUT_S = 120
URL_FETCH_TIMEOUT_S    = 30

ALLOWED_URL_SCHEMES = {"http", "https"}     # ingest_url SSRF guard

# Availability caching: a verdict is re-checked after the TTL (so a server
# notices Ollama coming up or going down), and failed singleton probes are
# rate-limited so callers don't pay the probe timeout on every request.
KB_AVAILABILITY_TTL_S     = 60.0
KB_PROBE_RETRY_INTERVAL_S = 30.0

# Directory ingestion: what to index and what to skip.
INGEST_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".rs", ".rb",
    ".md", ".rst", ".txt", ".toml", ".yaml", ".yml", ".cfg", ".ini",
    ".sql", ".sh",
}
IGNORE_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "env", "node_modules",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", "dist", "build",
    ".chroma", ".spec_cache", ".idea", ".vscode", ".eggs",
}
MAX_INGEST_FILE_BYTES = 1_000_000   # skip binaries / generated monsters

# Code-aware chunking: extension → langchain Language enum member name.
_EXT_LANGUAGE = {
    ".py": "PYTHON", ".js": "JS", ".jsx": "JS", ".ts": "TS", ".tsx": "TS",
    ".go": "GO", ".java": "JAVA", ".rs": "RUST", ".rb": "RUBY",
    ".md": "MARKDOWN",
}

_NS_UNSAFE_RE     = re.compile(r"[^a-zA-Z0-9._-]+")
_SCRIPT_STYLE_RE  = re.compile(r"<(script|style)[^>]*>.*?</\1\s*>",
                               re.DOTALL | re.IGNORECASE)
_HTML_TAG_RE      = re.compile(r"<[^>]+>")


class KnowledgeBaseUnavailable(RuntimeError):
    """Ingest/retrieve attempted while the knowledge base is unavailable."""


@dataclass(frozen=True)
class RetrievedChunk:
    content: str
    source: str          # file path / URL / "project:<name>/<relpath>"
    namespace: str
    score: float         # similarity, higher = better (1 - cosine distance)


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def _chunk_params(settings: Settings, kind: str) -> tuple[int, int]:
    """(size, overlap) for *kind* in {'code', 'prose'} from rag.chunk config."""
    chunk = settings.get("rag", "chunk", default={}) or {}
    size = int(chunk.get(f"{kind}_size", DEFAULT_CHUNK[f"{kind}_size"]))
    overlap = int(chunk.get(f"{kind}_overlap", DEFAULT_CHUNK[f"{kind}_overlap"]))
    return size, overlap


def _sliding_window_split(text: str, size: int, overlap: int) -> list[str]:
    """Pure-stdlib fallback splitter: fixed windows stepped by size - overlap."""
    if not text:
        return []
    if len(text) <= size:
        return [text]
    step = max(1, size - overlap)
    chunks = []
    start = 0
    while start < len(text):
        chunks.append(text[start:start + size])
        if start + size >= len(text):
            break
        start += step
    return chunks


def _split_text(text: str, source: str, settings: Settings) -> list[str]:
    """
    Code-aware chunking: known code/markdown extensions use the language-aware
    splitter with code-sized chunks; everything else is treated as prose.
    Falls back to _sliding_window_split when langchain_text_splitters is absent.
    """
    ext = Path(str(source)).suffix.lower()
    lang_name = _EXT_LANGUAGE.get(ext)
    kind = "code" if lang_name else "prose"
    size, overlap = _chunk_params(settings, kind)

    try:
        from langchain_text_splitters import Language, RecursiveCharacterTextSplitter
    except ImportError:
        return _sliding_window_split(text, size, overlap)

    if lang_name and hasattr(Language, lang_name):
        splitter = RecursiveCharacterTextSplitter.from_language(
            language=getattr(Language, lang_name),
            chunk_size=size, chunk_overlap=overlap,
        )
    else:
        splitter = RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=overlap)
    return splitter.split_text(text)


# ---------------------------------------------------------------------------
# Embedders (built lazily; injectable for tests)
# ---------------------------------------------------------------------------

class _OllamaEmbedder:
    """Embeds via the Ollama HTTP API using `requests` directly."""

    def __init__(self, model: str, base_url: str):
        self.model = model
        self.base_url = base_url.rstrip("/")

    def probe(self) -> Optional[str]:
        """None when reachable and the model is pulled; else a reason string."""
        try:
            resp = requests.get(f"{self.base_url}/api/tags",
                                timeout=OLLAMA_PROBE_TIMEOUT_S)
        except Exception as exc:   # noqa: BLE001 — availability check must not raise
            return f"Ollama unreachable at {self.base_url} ({type(exc).__name__})"
        if resp.status_code != 200:
            return f"Ollama at {self.base_url} returned HTTP {resp.status_code}"
        names = [m.get("name", "") for m in (resp.json().get("models") or [])]
        wanted = self.model.split(":", 1)[0]
        if not any(n == self.model or n.split(":", 1)[0] == wanted for n in names):
            return (f"embedding model {self.model!r} not found in Ollama "
                    f"(run: ollama pull {self.model})")
        return None

    def embed(self, texts: list[str]) -> list[list[float]]:
        resp = requests.post(
            f"{self.base_url}/api/embed",
            json={"model": self.model, "input": list(texts)},
            timeout=OLLAMA_EMBED_TIMEOUT_S,
        )
        resp.raise_for_status()
        data = resp.json()
        vectors = data.get("embeddings")
        if vectors is None and "embedding" in data:     # legacy /api/embeddings shape
            vectors = [data["embedding"]]
        if vectors and isinstance(vectors[0], (int, float)):  # flat single vector
            vectors = [vectors]
        return vectors or []


class _OpenAIEmbedder:
    """Wraps langchain_openai.OpenAIEmbeddings (imported lazily)."""

    def __init__(self, model: str, api_key_env: str):
        self.model = model
        self.api_key_env = api_key_env
        self._impl: Optional[Any] = None

    def probe(self) -> Optional[str]:
        try:
            import langchain_openai     # noqa: F401 — availability check only
        except ImportError:
            return ("OpenAI embeddings need langchain-openai "
                    "(pip install langchain-openai)")
        if not os.getenv(self.api_key_env):
            return f"{self.api_key_env} is not set"
        return None

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self._impl is None:
            from langchain_openai import OpenAIEmbeddings
            self._impl = OpenAIEmbeddings(model=self.model)
        return self._impl.embed_documents(list(texts))


def _build_embedder(settings: Settings) -> tuple[Optional[Any], Optional[str]]:
    """(embedder, None) from the rag.embedding spec, or (None, reason)."""
    spec = settings.get("rag", "embedding", default=DEFAULT_EMBEDDING) or ""
    if "/" not in spec:
        return None, (f"malformed rag.embedding spec {spec!r} "
                      f"(expected 'provider/model')")
    provider, model = spec.split("/", 1)
    provider = provider.strip().lower()
    if provider == "ollama":
        base_url = settings.get("providers", "ollama", "base_url",
                                default="http://localhost:11434")
        return _OllamaEmbedder(model, base_url), None
    if provider == "openai":
        key_env = settings.get("providers", "openai", "api_key_env",
                               default="OPENAI_API_KEY")
        return _OpenAIEmbedder(model, key_env), None
    return None, (f"unknown embedding provider {provider!r} "
                  f"(supported: ollama, openai)")


# ---------------------------------------------------------------------------
# Chroma helpers
# ---------------------------------------------------------------------------

def _default_client_factory(persist_dir: str) -> Any:
    import chromadb
    return chromadb.PersistentClient(path=str(persist_dir))


def _collection_name(namespace: str) -> str:
    """
    Sanitised, length-safe chroma collection name for *namespace*.

    Injective: whenever sanitisation/truncation would be lossy (unsafe chars,
    trailing punctuation, over-length), a short digest of the raw namespace is
    appended so distinct namespaces ('team a' vs 'team-a') can never share a
    collection. Already-safe names ('global', 'past_projects') keep their
    historical ns_<namespace> form.
    """
    raw = str(namespace)
    safe = _NS_UNSAFE_RE.sub("-", raw).strip("-")
    candidate = f"{COLLECTION_PREFIX}{safe}"
    if (safe == raw and len(candidate) <= CHROMA_NAME_MAX
            and candidate.rstrip("-._") == candidate):   # lossless mapping
        return candidate
    digest = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:NS_DIGEST_LEN]
    max_stem = CHROMA_NAME_MAX - len(COLLECTION_PREFIX) - NS_DIGEST_LEN - 1
    stem = safe[:max_stem].rstrip("-._")
    if stem:
        return f"{COLLECTION_PREFIX}{stem}-{digest}"
    return f"{COLLECTION_PREFIX}{digest}"


def _chunk_id(source: str, index: int, content: str) -> str:
    """
    Deterministic id over the FULL chunk content, so re-ingesting identical
    content upserts in place while distinct chunks (even ones sharing a long
    prefix) always get distinct ids.
    """
    raw = f"{source}\x00{index}\x00{content}"
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:ID_HASH_LEN]


# ---------------------------------------------------------------------------
# URL / PDF loading (lazy, with stdlib fallbacks)
# ---------------------------------------------------------------------------

def _validate_ingest_url(url: str) -> None:
    """
    SSRF guard for user-supplied ingest URLs: allow only http/https and refuse
    hosts that resolve to loopback / private / link-local / reserved /
    multicast / unspecified addresses (cloud metadata endpoints, internal
    services, ...).

    Raises ValueError with a clean, client-safe message (no resolved IPs, no
    upstream details) — callers may surface it to API clients.
    """
    parsed = urlparse(str(url))
    if (parsed.scheme or "").lower() not in ALLOWED_URL_SCHEMES:
        raise ValueError("ingest URL must use http or https")
    host = parsed.hostname
    if not host:
        raise ValueError("ingest URL has no host")
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:   # gaierror is an OSError subclass
        raise ValueError("ingest URL host could not be resolved") from exc
    if not infos:
        raise ValueError("ingest URL host could not be resolved")
    for info in infos:
        raw_addr = str(info[4][0]).split("%", 1)[0]     # drop IPv6 scope id
        try:
            addr = ipaddress.ip_address(raw_addr)
        except ValueError as exc:           # unparseable → fail closed
            raise ValueError("ingest URL resolves to a non-public address") from exc
        if (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_reserved or addr.is_multicast or addr.is_unspecified):
            raise ValueError("ingest URL resolves to a non-public address")


def _fetch_url(url: str) -> str:
    try:
        from langchain_community.document_loaders import WebBaseLoader
    except ImportError:
        return _fetch_url_fallback(url)
    docs = WebBaseLoader(url).load()
    return "\n\n".join(d.page_content for d in docs)


def _fetch_url_fallback(url: str) -> str:
    """requests + regex tag stripping when langchain_community is absent."""
    resp = requests.get(url, timeout=URL_FETCH_TIMEOUT_S)
    resp.raise_for_status()
    text = _SCRIPT_STYLE_RE.sub(" ", resp.text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise KnowledgeBaseUnavailable(
            "PDF ingestion requires pypdf (pip install pypdf)"
        ) from exc
    reader = PdfReader(str(path))
    return "\n\n".join((page.extract_text() or "") for page in reader.pages)


# ---------------------------------------------------------------------------
# KnowledgeBase
# ---------------------------------------------------------------------------

class KnowledgeBase:
    """
    Namespaced vector store over ChromaDB. All dependencies resolve lazily on
    first use; `embedder` and `client_factory` are injectable for tests.
    """

    def __init__(self, persist_dir: Optional[str] = None,
                 embedder: Optional[Any] = None,
                 client_factory: Optional[Callable[[str], Any]] = None,
                 settings: Optional[Settings] = None):
        self._settings = settings or get_settings()
        self._persist_dir = str(
            persist_dir
            or self._settings.get("rag", "persist_dir", default=DEFAULT_PERSIST_DIR)
        )
        self._embedder = embedder
        self._embedder_reason: Optional[str] = None
        self._client_factory = client_factory
        self._client: Optional[Any] = None
        self._availability: Optional[tuple[bool, Optional[str]]] = None
        self._availability_expires_at = 0.0     # monotonic; TTL for re-probes
        self._availability_permanent = False    # missing dep / bad spec: latch

    # -- availability --------------------------------------------------------

    @property
    def available(self) -> bool:
        return self._check()[0]

    @property
    def unavailable_reason(self) -> Optional[str]:
        return self._check()[1]

    def _check(self) -> tuple[bool, Optional[str]]:
        """Cached probe result with a TTL, so a verdict (either way) can change
        when the embedder comes up or goes down. Permanent failures (missing
        dependency, malformed spec) are latched and never re-probed."""
        now = time.monotonic()
        if self._availability is None or (
                not self._availability_permanent
                and now >= self._availability_expires_at):
            self._availability = self._probe()
            self._availability_expires_at = now + KB_AVAILABILITY_TTL_S
        return self._availability

    def _probe(self) -> tuple[bool, Optional[str]]:
        self._availability_permanent = False
        if self._client_factory is None:
            try:
                import chromadb     # noqa: F401 — availability check only
            except ImportError:
                self._availability_permanent = True
                return False, "chromadb is not installed (pip install chromadb)"
        embedder = self._get_embedder()
        if embedder is None:
            self._availability_permanent = True     # malformed/unknown spec
            return False, self._embedder_reason
        probe = getattr(embedder, "probe", None)
        if callable(probe):
            reason = probe()
            if reason:
                return False, reason    # transient: embedder may come up later
        return True, None

    def _ensure_available(self) -> None:
        ok, reason = self._check()
        if not ok:
            raise KnowledgeBaseUnavailable(reason or "knowledge base unavailable")

    # -- lazy collaborators --------------------------------------------------

    def _get_embedder(self) -> Optional[Any]:
        if self._embedder is None and self._embedder_reason is None:
            self._embedder, self._embedder_reason = _build_embedder(self._settings)
        return self._embedder

    def _get_client(self) -> Any:
        if self._client is None:
            factory = self._client_factory or _default_client_factory
            self._client = factory(self._persist_dir)
        return self._client

    def _collection(self, namespace: str) -> Any:
        return self._get_client().get_or_create_collection(
            name=_collection_name(namespace),
            metadata={"hnsw:space": "cosine", "raw_namespace": str(namespace)},
        )

    # -- ingestion -----------------------------------------------------------

    def ingest_text(self, text: str, source: str,
                    namespace: str = DEFAULT_NAMESPACE) -> int:
        """Chunk, embed (one batched call), and upsert *text*. Returns chunk count."""
        self._ensure_available()
        if not (text or "").strip():
            return 0
        chunks = [c for c in _split_text(text, source, self._settings) if c.strip()]
        if not chunks:
            return 0
        vectors = self._get_embedder().embed(chunks)
        collection = self._collection(namespace)
        # Replace, don't accumulate: an edited document produces different
        # chunk ids, so upsert alone would leave the old version's chunks
        # alive alongside the new ones.
        collection.delete(where={"source": str(source)})
        collection.upsert(
            ids=[_chunk_id(source, i, c) for i, c in enumerate(chunks)],
            embeddings=vectors,
            documents=chunks,
            metadatas=[{"source": str(source), "namespace": namespace, "chunk": i}
                       for i in range(len(chunks))],
        )
        return len(chunks)

    def ingest_file(self, path, namespace: str = DEFAULT_NAMESPACE) -> int:
        p = Path(path)
        if p.suffix.lower() == ".pdf":
            text = _read_pdf(p)
        else:
            text = p.read_text(encoding="utf-8", errors="replace")
        return self.ingest_text(text, source=str(p), namespace=namespace)

    def ingest_url(self, url: str, namespace: str = DEFAULT_NAMESPACE) -> int:
        _validate_ingest_url(url)   # SSRF guard — raises ValueError, no fetch
        return self.ingest_text(_fetch_url(url), source=url, namespace=namespace)

    def ingest_directory(self, path, namespace: str = DEFAULT_NAMESPACE) -> int:
        """Walk *path* indexing code + docs files, skipping vendored/VCS dirs."""
        root = Path(path)
        total = 0
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(root).parts
            dirs, name = rel_parts[:-1], rel_parts[-1]
            if any(d in IGNORE_DIRS or d.startswith(".") for d in dirs):
                continue
            if name.startswith(".") or p.suffix.lower() not in INGEST_EXTENSIONS:
                continue
            try:
                if p.stat().st_size > MAX_INGEST_FILE_BYTES:
                    continue
                total += self.ingest_file(p, namespace=namespace)
            except (OSError, KnowledgeBaseUnavailable):
                continue
        return total

    # -- retrieval -----------------------------------------------------------

    def retrieve(self, query: str, namespace: str = DEFAULT_NAMESPACE,
                 k: int = 4) -> list[RetrievedChunk]:
        """Top-*k* chunks from *namespace* by similarity (best first)."""
        self._ensure_available()
        if k <= 0 or not (query or "").strip():
            return []
        collection = self._collection(namespace)
        count = collection.count()
        if count == 0:
            return []
        vector = self._get_embedder().embed([query])[0]
        result = collection.query(
            query_embeddings=[vector],
            n_results=min(k, count),
            include=["documents", "metadatas", "distances"],
            # Defence in depth: even if two namespaces ever ended up in one
            # collection (legacy data), never leak chunks across namespaces.
            where={"namespace": namespace},
        )
        docs      = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        chunks = [
            RetrievedChunk(
                content=doc,
                source=str((meta or {}).get("source", "")),
                namespace=namespace,
                score=1.0 - float(dist),
            )
            for doc, meta, dist in zip(docs, metadatas, distances)
        ]
        chunks.sort(key=lambda c: c.score, reverse=True)
        return chunks

    def stats(self) -> dict[str, int]:
        """{namespace: chunk_count} across every ns_* collection."""
        client = self._get_client()
        counts: dict[str, int] = {}
        for entry in client.list_collections():
            if isinstance(entry, str):                  # chroma >= 0.6 returns names
                name, collection = entry, client.get_collection(entry)
            else:
                name, collection = entry.name, entry
            if not name.startswith(COLLECTION_PREFIX):
                continue
            meta = getattr(collection, "metadata", None) or {}
            raw = meta.get("raw_namespace") or name[len(COLLECTION_PREFIX):]
            counts[str(raw)] = int(collection.count())
        return counts


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_KB: Optional[KnowledgeBase] = None
_KB_RESOLVED = False        # latched only for outcomes that cannot change at runtime
_KB_NEXT_PROBE_AT = 0.0     # monotonic deadline rate-limiting failed re-probes


def get_knowledge_base() -> Optional[KnowledgeBase]:
    """
    Cached shared KnowledgeBase, or None when rag.enabled is off or the KB is
    unavailable (missing deps / unreachable embedder). Never raises.

    Permanent outcomes (RAG disabled, chromadb not installed, malformed
    embedding spec) are latched for the process lifetime. Transient ones
    (embedder unreachable / model not pulled) are re-probed at most every
    KB_PROBE_RETRY_INTERVAL_S, so a long-lived server recovers once e.g.
    Ollama comes up — without paying the probe timeout on every request.
    """
    global _KB, _KB_RESOLVED, _KB_NEXT_PROBE_AT
    if _KB_RESOLVED:
        return _KB
    now = time.monotonic()
    if now < _KB_NEXT_PROBE_AT:
        return None
    kb: Optional[KnowledgeBase] = None
    permanent = False
    try:
        settings = get_settings()
        if not settings.get("rag", "enabled", default=False):
            permanent = True
        else:
            candidate = KnowledgeBase(settings=settings)
            if candidate.available:
                kb = candidate
            else:
                permanent = bool(candidate._availability_permanent)
    except Exception:   # noqa: BLE001 — retrieval is optional, never fatal
        kb, permanent = None, False
    if kb is not None or permanent:
        _KB, _KB_RESOLVED = kb, True
    else:
        _KB_NEXT_PROBE_AT = now + KB_PROBE_RETRY_INTERVAL_S
    return kb


def reset_knowledge_base() -> None:
    """Clear the cached singleton (tests / after config changes)."""
    global _KB, _KB_RESOLVED, _KB_NEXT_PROBE_AT
    _KB, _KB_RESOLVED, _KB_NEXT_PROBE_AT = None, False, 0.0


# ---------------------------------------------------------------------------
# Agent-facing helpers (called by pipeline.py)
# ---------------------------------------------------------------------------

def retrieve_for_agent(agent: str, query: str,
                       project_namespace: Optional[str] = None,
                       ) -> tuple[str, list[RetrievedChunk]]:
    """
    Retrieve context for *agent* per its rag.budgets entry ({namespace: k};
    the special key "project" maps to *project_namespace*). Returns a
    formatted context block plus the merged chunks sorted by score, or
    ("", []) when the KB is off, the agent has no budgets, or nothing matched.
    """
    kb = get_knowledge_base()
    if kb is None:
        return "", []
    budgets = (get_settings().get("rag", "budgets", default={}) or {}).get(agent)
    if not budgets:
        return "", []

    chunks: list[RetrievedChunk] = []
    for ns_key, k in budgets.items():
        namespace = project_namespace if ns_key == PROJECT_BUDGET_KEY else ns_key
        if not namespace:
            continue
        try:
            chunks.extend(kb.retrieve(query, namespace=namespace, k=int(k)))
        except Exception:   # noqa: BLE001 — retrieval is optional, never fatal
            continue
    if not chunks:
        return "", []

    chunks.sort(key=lambda c: c.score, reverse=True)
    block = "\n\n".join(
        f"### Source: {c.source} ({c.namespace})\n{c.content}" for c in chunks
    )
    return block, chunks


def index_project(project_dir) -> int:
    """
    Project memory: index a completed run's spec + code + tests into the
    "past_projects" namespace. Returns total chunks; never raises.
    """
    try:
        kb = get_knowledge_base()
        if kb is None:
            return 0
        root = Path(project_dir)
        targets = [root / "spec.md"]
        targets += sorted((root / "src").rglob("*.py"))
        targets += sorted((root / "tests").rglob("*.py"))
        total = 0
        for p in targets:
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            total += kb.ingest_text(
                p.read_text(encoding="utf-8", errors="replace"),
                source=f"project:{root.name}/{rel}",
                namespace=PAST_PROJECTS_NAMESPACE,
            )
        return total
    except Exception:   # noqa: BLE001 — project memory is best-effort
        return 0
