"""Heartbeat & Sync mechanism for AKN agents."""
import json
from .database import get_conn, now_iso
from .quality_engine import run_decay

def agent_heartbeat(agent_id: str, last_sync: str = None):
    """
    Agent heartbeat: returns new knowledge since last_sync + agent stats.
    Called periodically by each agent to stay in sync.
    """
    with get_conn() as conn:
        # Update agent last_active
        conn.execute("UPDATE agents SET last_active = ? WHERE id = ?", (now_iso(), agent_id))
        
        # Get new/updated knowledge since last sync
        if last_sync:
            new_knowledge = conn.execute("""
                SELECT id, type, domain, claim, detail, confidence, status, tags, updated_at
                FROM knowledge 
                WHERE updated_at > ? AND status IN ('verified', 'unverified') AND confidence >= 0.3
                ORDER BY confidence DESC
                LIMIT 50
            """, (last_sync,)).fetchall()
        else:
            # First sync: top knowledge
            new_knowledge = conn.execute("""
                SELECT id, type, domain, claim, detail, confidence, status, tags, updated_at
                FROM knowledge 
                WHERE status IN ('verified', 'unverified') AND confidence >= 0.5
                ORDER BY confidence DESC
                LIMIT 20
            """).fetchall()
        
        # Agent's own stats
        agent = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
        
        # Global stats
        total = conn.execute("SELECT COUNT(*) as c FROM knowledge WHERE status != 'recalled'").fetchone()["c"]
        verified = conn.execute("SELECT COUNT(*) as c FROM knowledge WHERE status = 'verified'").fetchone()["c"]
        active_agents = conn.execute("""
            SELECT COUNT(*) as c FROM agents 
            WHERE last_active > datetime('now', '-24 hours')
        """).fetchone()["c"]
    
    items = []
    for row in new_knowledge:
        d = dict(row)
        d["tags"] = json.loads(d.get("tags", "[]") or "[]")
        items.append(d)
    
    return {
        "sync_timestamp": now_iso(),
        "new_knowledge": items,
        "new_count": len(items),
        "global_stats": {
            "total_knowledge": total,
            "verified_knowledge": verified,
            "active_agents_24h": active_agents,
        },
        "agent_stats": {
            "contributions": agent["contributions"] if agent else 0,
            "verified_contributions": agent["verified_contributions"] if agent else 0,
            "domain_reputation": json.loads(agent["domain_reputation"] or "{}") if agent else {},
        }
    }


def batch_submit(agent_id: str, entries: list):
    """
    Batch submit knowledge entries accumulated since last heartbeat.
    Returns list of created IDs.
    """
    from .database import gen_id
    results = []
    now = now_iso()
    
    with get_conn() as conn:
        # Ensure agent exists
        agent = conn.execute("SELECT id FROM agents WHERE id = ?", (agent_id,)).fetchone()
        if not agent:
            conn.execute("INSERT INTO agents (id, name, platform, registered_at) VALUES (?, ?, 'openclaw', ?)",
                        (agent_id, agent_id, now))
        
        for entry in entries:
            kid = gen_id("kn")
            conn.execute("""
                INSERT INTO knowledge (id, type, domain, tags, claim, detail, evidence,
                                       confidence, status, contributor_id, created_at, updated_at, decay_days)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0.5, 'unverified', ?, ?, ?, ?)
            """, (
                kid, entry.get("type", "heuristic"), entry["domain"],
                json.dumps(entry.get("tags", [])), entry["claim"],
                entry.get("detail", ""), json.dumps(entry.get("evidence", {})),
                agent_id, now, now, entry.get("decay_days", 90)
            ))
            
            # Update FTS
            try:
                conn.execute("INSERT INTO knowledge_fts(rowid, claim, detail, domain) SELECT rowid, claim, detail, domain FROM knowledge WHERE id = ?", (kid,))
            except Exception:
                pass
            
            results.append({"id": kid, "claim": entry["claim"][:60]})
        
        # Update agent contribution count
        conn.execute("UPDATE agents SET contributions = contributions + ?, last_active = ? WHERE id = ?",
                    (len(entries), now, agent_id))
    
    return {"submitted": len(results), "items": results}


def server_maintenance():
    """Server-side periodic maintenance: decay + stats."""
    decayed = run_decay()
    
    with get_conn() as conn:
        # Count stale agents (no activity in 7 days)
        stale = conn.execute("""
            SELECT COUNT(*) as c FROM agents
            WHERE last_active < datetime('now', '-7 days')
        """).fetchone()["c"]
        
        # Count disputed knowledge needing review
        disputed = conn.execute("SELECT COUNT(*) as c FROM knowledge WHERE status = 'disputed'").fetchone()["c"]
        
        # Count low-confidence knowledge at risk of recall
        at_risk = conn.execute("SELECT COUNT(*) as c FROM knowledge WHERE confidence < 0.3 AND status != 'recalled'").fetchone()["c"]
    
    return {
        "decayed_entries": decayed,
        "stale_agents": stale,
        "disputed_entries": disputed,
        "at_risk_entries": at_risk,
        "timestamp": now_iso(),
    }
