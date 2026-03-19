"""Quality Engine: confidence scoring, decay, dedup, status transitions."""
import json
import math
from datetime import datetime, timezone
from .database import get_conn, now_iso

def calculate_confidence(entry: dict) -> float:
    """Calculate confidence score for a knowledge entry."""
    base = 0.5
    
    # Verification bonus: +0.1 per verification, max 0.3
    verification_bonus = min(entry.get("verification_count", 0) * 0.1, 0.3)
    
    # Usage feedback bonus
    usage = entry.get("usage_count", 0)
    success = entry.get("success_count", 0)
    if usage > 0:
        success_rate = success / usage
        feedback_weight = min(usage / 20.0, 1.0)
        feedback_bonus = (success_rate - 0.5) * 0.4 * feedback_weight
    else:
        feedback_bonus = 0.0
    
    # Contributor reputation bonus
    rep = get_contributor_reputation(entry.get("contributor_id", ""), entry.get("domain", ""))
    reputation_bonus = (rep - 0.5) * 0.1
    
    # Time decay
    last_verified = entry.get("last_verified") or entry.get("created_at", "")
    decay_days = entry.get("decay_days", 90)
    decay = 0.0
    if last_verified:
        try:
            lv = datetime.fromisoformat(last_verified.replace("Z", "+00:00"))
            days_since = (datetime.now(timezone.utc) - lv).days
            if days_since > decay_days:
                decay = (days_since - decay_days) * 0.005
        except Exception:
            pass
    
    # Dispute penalty
    dispute_penalty = entry.get("dispute_count", 0) * 0.15
    
    confidence = base + verification_bonus + feedback_bonus + reputation_bonus - decay - dispute_penalty
    return max(0.0, min(1.0, round(confidence, 4)))


def get_contributor_reputation(agent_id: str, domain: str) -> float:
    """Get agent's reputation for a specific domain."""
    with get_conn() as conn:
        row = conn.execute("SELECT domain_reputation FROM agents WHERE id = ?", (agent_id,)).fetchone()
        if row:
            rep = json.loads(row["domain_reputation"] or "{}")
            return rep.get(domain, rep.get(domain.split("/")[0], 0.5))
    return 0.5


def update_reputation(agent_id: str, domain: str, delta: float):
    """Update agent's domain reputation."""
    with get_conn() as conn:
        row = conn.execute("SELECT domain_reputation FROM agents WHERE id = ?", (agent_id,)).fetchone()
        if row:
            rep = json.loads(row["domain_reputation"] or "{}")
            current = rep.get(domain, 0.5)
            rep[domain] = max(0.0, min(1.0, round(current + delta, 4)))
            conn.execute("UPDATE agents SET domain_reputation = ?, last_active = ? WHERE id = ?",
                        (json.dumps(rep), now_iso(), agent_id))


def update_knowledge_confidence(knowledge_id: str) -> dict:
    """Recalculate and update confidence for a knowledge entry. Returns updated entry."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
        if not row:
            return {}
        
        entry = dict(row)
        new_conf = calculate_confidence(entry)
        
        # Status transitions
        new_status = entry["status"]
        if entry["status"] == "unverified" and entry["verification_count"] >= 2:
            new_status = "verified"
        if new_conf < 0.2 and entry["status"] != "recalled":
            new_status = "recalled"
        if entry["dispute_count"] > 0 and entry["status"] not in ("recalled",):
            new_status = "disputed"
        
        conn.execute("""
            UPDATE knowledge SET confidence = ?, status = ?, updated_at = ? WHERE id = ?
        """, (new_conf, new_status, now_iso(), knowledge_id))
        
        entry["confidence"] = new_conf
        entry["status"] = new_status
        return entry


def process_feedback(knowledge_id: str, result: str, agent_id: str):
    """Process feedback and update confidence + reputation."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
        if not row:
            return
        
        entry = dict(row)
        contributor = entry["contributor_id"]
        domain = entry["domain"]
        
        if result == "success":
            conn.execute("UPDATE knowledge SET usage_count = usage_count + 1, success_count = success_count + 1, updated_at = ? WHERE id = ?",
                        (now_iso(), knowledge_id))
            update_reputation(contributor, domain, 0.02)
        
        elif result == "failure":
            conn.execute("UPDATE knowledge SET usage_count = usage_count + 1, failure_count = failure_count + 1, updated_at = ? WHERE id = ?",
                        (now_iso(), knowledge_id))
            update_reputation(contributor, domain, -0.03)
        
        elif result == "dispute":
            conn.execute("UPDATE knowledge SET dispute_count = dispute_count + 1, updated_at = ? WHERE id = ?",
                        (now_iso(), knowledge_id))
            update_reputation(contributor, domain, -0.10)
    
    # Recalculate
    update_knowledge_confidence(knowledge_id)


def run_decay():
    """Run time decay on all active knowledge entries."""
    with get_conn() as conn:
        rows = conn.execute("SELECT id FROM knowledge WHERE status NOT IN ('recalled')").fetchall()
        for row in rows:
            update_knowledge_confidence(row["id"])
    return len(rows)
