"""Full-text search using SQLite FTS5."""
from .database import get_conn

def search_knowledge(domain=None, q=None, type_filter=None, status_filter=None,
                     min_confidence=0.3, limit=10, offset=0, sort="confidence"):
    """Search knowledge entries with filters."""
    conditions = ["k.status != 'recalled'", f"k.confidence >= {min_confidence}"]
    params = []
    
    if domain:
        conditions.append("k.domain LIKE ?")
        params.append(f"{domain}%")
    
    if type_filter:
        conditions.append("k.type = ?")
        params.append(type_filter)
    
    if status_filter:
        conditions.append("k.status = ?")
        params.append(status_filter)
    
    where = " AND ".join(conditions)
    
    # Sort
    order_map = {
        "confidence": "k.confidence DESC",
        "recent": "k.created_at DESC",
        "usage": "k.usage_count DESC",
    }
    order = order_map.get(sort, "k.confidence DESC")
    
    if q:
        # FTS search
        sql = f"""
            SELECT k.*, a.name as contributor_name, a.domain_reputation
            FROM knowledge k
            LEFT JOIN agents a ON k.contributor_id = a.id
            WHERE k.rowid IN (
                SELECT rowid FROM knowledge_fts WHERE knowledge_fts MATCH ?
            ) AND {where}
            ORDER BY {order}
            LIMIT ? OFFSET ?
        """
        params = [q] + params + [limit, offset]
        
        count_sql = f"""
            SELECT COUNT(*) as total FROM knowledge k
            WHERE k.rowid IN (
                SELECT rowid FROM knowledge_fts WHERE knowledge_fts MATCH ?
            ) AND {where}
        """
        count_params = [q] + params[1:-2]
    else:
        sql = f"""
            SELECT k.*, a.name as contributor_name, a.domain_reputation
            FROM knowledge k
            LEFT JOIN agents a ON k.contributor_id = a.id
            WHERE {where}
            ORDER BY {order}
            LIMIT ? OFFSET ?
        """
        params = params + [limit, offset]
        
        count_sql = f"SELECT COUNT(*) as total FROM knowledge k WHERE {where}"
        count_params = params[:-2]
    
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        total = conn.execute(count_sql, count_params).fetchone()["total"]
    
    return [dict(r) for r in rows], total


def get_domain_stats():
    """Get statistics per domain."""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT domain, 
                   COUNT(*) as count,
                   ROUND(AVG(confidence), 3) as avg_confidence,
                   SUM(CASE WHEN status='verified' THEN 1 ELSE 0 END) as verified_count
            FROM knowledge
            WHERE status != 'recalled'
            GROUP BY domain
            ORDER BY count DESC
        """).fetchall()
    return [dict(r) for r in rows]
