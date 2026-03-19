"""
Semantic search enhancement for AKN.
Dual-mode: keyword (FTS5) + semantic (embedding similarity).

Embedding strategy:
- Default: use a lightweight local model (if sentence-transformers installed)
- Fallback: API-based embedding (OpenAI/Anthropic compatible)
- Graceful degradation: if neither available, fall back to FTS5 only
"""
import json
import os
import math
import hashlib
from .database import get_conn, now_iso

# Try to import embedding support
EMBEDDING_AVAILABLE = False
EMBEDDING_DIM = 0

try:
    from sentence_transformers import SentenceTransformer
    _model = None
    
    def get_model():
        global _model
        if _model is None:
            model_name = os.environ.get("AKN_EMBED_MODEL", "all-MiniLM-L6-v2")
            _model = SentenceTransformer(model_name)
        return _model
    
    def compute_embedding(text: str) -> list[float]:
        model = get_model()
        return model.encode(text).tolist()
    
    EMBEDDING_AVAILABLE = True
    EMBEDDING_DIM = 384  # all-MiniLM-L6-v2
    
except ImportError:
    # Try API-based embedding
    import urllib.request
    
    EMBED_API_URL = os.environ.get("AKN_EMBED_API_URL", "")
    EMBED_API_KEY = os.environ.get("AKN_EMBED_API_KEY", "")
    
    if EMBED_API_URL and EMBED_API_KEY:
        def compute_embedding(text: str) -> list[float]:
            req = urllib.request.Request(EMBED_API_URL, method="POST")
            req.add_header("Authorization", f"Bearer {EMBED_API_KEY}")
            req.add_header("Content-Type", "application/json")
            data = json.dumps({"input": text, "model": os.environ.get("AKN_EMBED_MODEL", "text-embedding-3-small")})
            resp = urllib.request.urlopen(req, data.encode(), timeout=10)
            result = json.loads(resp.read())
            return result["data"][0]["embedding"]
        
        EMBEDDING_AVAILABLE = True
        EMBEDDING_DIM = 1536
    else:
        def compute_embedding(text: str) -> list[float]:
            return []


def init_embedding_table():
    """Create embedding storage table."""
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_embeddings (
                knowledge_id TEXT PRIMARY KEY REFERENCES knowledge(id),
                embedding TEXT NOT NULL,
                model TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)


def store_embedding(knowledge_id: str, claim: str, detail: str = ""):
    """Compute and store embedding for a knowledge entry."""
    if not EMBEDDING_AVAILABLE:
        return
    
    text = f"{claim}. {detail}" if detail else claim
    embedding = compute_embedding(text)
    if not embedding:
        return
    
    with get_conn() as conn:
        conn.execute("""
            INSERT OR REPLACE INTO knowledge_embeddings (knowledge_id, embedding, model, created_at)
            VALUES (?, ?, ?, ?)
        """, (knowledge_id, json.dumps(embedding), os.environ.get("AKN_EMBED_MODEL", "local"), now_iso()))


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two vectors."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def semantic_search(query: str, domain: str = None, min_confidence: float = 0.3,
                    limit: int = 10, threshold: float = 0.5) -> list[dict]:
    """
    Semantic similarity search.
    Returns knowledge entries ranked by embedding similarity to query.
    """
    if not EMBEDDING_AVAILABLE:
        return []
    
    query_embedding = compute_embedding(query)
    if not query_embedding:
        return []
    
    # Get all embeddings (for MVP; use vector DB for scale)
    conditions = ["k.status != 'recalled'", f"k.confidence >= {min_confidence}"]
    params = []
    if domain:
        conditions.append("k.domain LIKE ?")
        params.append(f"{domain}%")
    
    where = " AND ".join(conditions)
    
    with get_conn() as conn:
        rows = conn.execute(f"""
            SELECT k.*, e.embedding, a.name as contributor_name
            FROM knowledge k
            JOIN knowledge_embeddings e ON k.id = e.knowledge_id
            LEFT JOIN agents a ON k.contributor_id = a.id
            WHERE {where}
        """, params).fetchall()
    
    # Compute similarities
    results = []
    for row in rows:
        entry = dict(row)
        stored_embedding = json.loads(entry.pop("embedding"))
        similarity = cosine_similarity(query_embedding, stored_embedding)
        
        if similarity >= threshold:
            entry["similarity"] = round(similarity, 4)
            entry["tags"] = json.loads(entry.get("tags", "[]") or "[]")
            entry["evidence"] = json.loads(entry.get("evidence", "{}") or "{}")
            results.append(entry)
    
    # Sort by similarity * confidence (hybrid score)
    results.sort(key=lambda x: x["similarity"] * 0.7 + x["confidence"] * 0.3, reverse=True)
    return results[:limit]


def hybrid_search(query: str, domain: str = None, min_confidence: float = 0.3,
                  limit: int = 10) -> tuple[list[dict], str]:
    """
    Hybrid search: semantic (if available) + FTS5 keyword, deduplicated.
    Returns (results, search_mode).
    """
    from .search import search_knowledge
    
    # Always do keyword search
    keyword_results, total = search_knowledge(
        domain=domain, q=query, min_confidence=min_confidence, limit=limit
    )
    
    if not EMBEDDING_AVAILABLE:
        return keyword_results, "keyword_only"
    
    # Also do semantic search
    semantic_results = semantic_search(
        query=query, domain=domain, min_confidence=min_confidence, limit=limit
    )
    
    # Merge & deduplicate, keeping best score
    seen_ids = set()
    merged = []
    
    # Semantic results first (usually more relevant)
    for item in semantic_results:
        if item["id"] not in seen_ids:
            seen_ids.add(item["id"])
            item["_source"] = "semantic"
            merged.append(item)
    
    # Then keyword results
    for item in keyword_results:
        if item["id"] not in seen_ids:
            seen_ids.add(item["id"])
            item["_source"] = "keyword"
            merged.append(item)
    
    return merged[:limit], "hybrid"
