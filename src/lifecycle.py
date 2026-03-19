"""Knowledge lifecycle management: versioning, archival, superseding."""
import json
from .database import get_conn, gen_id, now_iso

def supersede_knowledge(old_id: str, new_entry: dict, agent_id: str) -> dict:
    """
    Mark old knowledge as superseded and create its replacement.
    Old entry gets status='recalled' + superseded_by pointer.
    New entry gets parent_id pointing back.
    """
    now = now_iso()
    new_id = gen_id("kn")
    
    with get_conn() as conn:
        old = conn.execute("SELECT * FROM knowledge WHERE id = ?", (old_id,)).fetchone()
        if not old:
            return {"error": "Old knowledge not found"}
        
        # Create new version
        conn.execute("""
            INSERT INTO knowledge (id, type, domain, tags, claim, detail, evidence,
                                   confidence, status, contributor_id, parent_id, created_at, updated_at, decay_days)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0.5, 'unverified', ?, ?, ?, ?, ?)
        """, (
            new_id,
            new_entry.get("type") or old["type"],
            new_entry.get("domain") or old["domain"],
            json.dumps(new_entry.get("tags", json.loads(old["tags"] or "[]"))),
            new_entry["claim"],
            new_entry.get("detail", ""),
            json.dumps(new_entry.get("evidence", {})),
            agent_id, old_id, now, now,
            new_entry.get("decay_days", old["decay_days"]),
        ))
        
        # Update FTS
        try:
            conn.execute("INSERT INTO knowledge_fts(rowid, claim, detail, domain) SELECT rowid, claim, detail, domain FROM knowledge WHERE id = ?", (new_id,))
        except Exception:
            pass
        
        # Mark old as recalled with pointer
        conn.execute("UPDATE knowledge SET status = 'recalled', updated_at = ? WHERE id = ?", (now, old_id))
        
        # Update agent stats
        conn.execute("UPDATE agents SET contributions = contributions + 1, last_active = ? WHERE id = ?",
                    (now, agent_id))
    
    return {
        "new_id": new_id,
        "superseded_id": old_id,
        "message": f"Knowledge {old_id} superseded by {new_id}",
    }


def archive_old_recalled(days: int = 180) -> dict:
    """
    Archive knowledge that has been recalled for more than N days.
    Moves to archive table and deletes from main table.
    """
    with get_conn() as conn:
        # Create archive table if not exists
        conn.execute("""
            CREATE TABLE IF NOT EXISTS knowledge_archive (
                id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                archived_at TEXT DEFAULT (datetime('now'))
            )
        """)
        
        # Find old recalled entries
        rows = conn.execute("""
            SELECT * FROM knowledge 
            WHERE status = 'recalled' 
            AND updated_at < datetime('now', ? || ' days')
        """, (f"-{days}",)).fetchall()
        
        archived = 0
        for row in rows:
            data = json.dumps(dict(row))
            conn.execute("INSERT OR REPLACE INTO knowledge_archive (id, data) VALUES (?, ?)",
                        (row["id"], data))
            conn.execute("DELETE FROM knowledge WHERE id = ?", (row["id"],))
            conn.execute("DELETE FROM knowledge_embeddings WHERE knowledge_id = ?", (row["id"],))
            archived += 1
    
    return {"archived": archived, "threshold_days": days}


def get_knowledge_history(knowledge_id: str) -> list[dict]:
    """Get the version chain of a knowledge entry (superseded_by / parent_id)."""
    chain = []
    visited = set()
    
    with get_conn() as conn:
        # Walk up: find ancestors via parent_id
        current = knowledge_id
        while current and current not in visited:
            visited.add(current)
            row = conn.execute("SELECT * FROM knowledge WHERE id = ?", (current,)).fetchone()
            if not row:
                break
            entry = dict(row)
            entry["tags"] = json.loads(entry.get("tags", "[]") or "[]")
            chain.insert(0, entry)  # prepend (oldest first)
            current = entry.get("parent_id")
        
        # Walk down: find descendants that superseded this entry
        current = knowledge_id
        visited_down = {knowledge_id}
        while True:
            row = conn.execute("SELECT * FROM knowledge WHERE parent_id = ? AND id NOT IN ({})".format(
                ",".join("?" * len(visited_down))
            ), (current, *visited_down)).fetchone()
            if not row:
                break
            entry = dict(row)
            entry["tags"] = json.loads(entry.get("tags", "[]") or "[]")
            chain.append(entry)
            visited_down.add(row["id"])
            current = row["id"]
    
    return chain
