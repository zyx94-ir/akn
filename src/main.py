"""AKN Server — Agent Knowledge Network."""
import json
import os
from fastapi import FastAPI, Query, HTTPException, Request, Depends
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from contextlib import asynccontextmanager

from .database import init_db, get_conn, gen_id, now_iso
from .models import (
    KnowledgeCreate, KnowledgeResponse, FeedbackCreate, FeedbackResponse,
    AgentCreate, AgentResponse, DomainStats
)
from .quality_engine import update_knowledge_confidence, process_feedback, run_decay
from .search import search_knowledge, get_domain_stats
from .auth import verify_admin

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield

app = FastAPI(
    title="AKN — Agent Knowledge Network",
    description="Centralized knowledge sharing network for AI agents",
    version="0.1.0",
    lifespan=lifespan,
)

# Templates & static
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")


# ==================== API ====================

@app.get("/api/v1/health")
def health():
    return {"status": "ok", "version": "0.1.0"}


# --- Knowledge ---

@app.post("/api/v1/knowledge", status_code=201)
def submit_knowledge(entry: KnowledgeCreate):
    """Submit a new knowledge entry."""
    kid = gen_id("kn")
    now = now_iso()
    
    with get_conn() as conn:
        # Ensure contributor exists
        agent = conn.execute("SELECT id FROM agents WHERE id = ?", (entry.contributor_id,)).fetchone()
        if not agent:
            # Auto-register agent
            conn.execute("INSERT INTO agents (id, name, platform, registered_at) VALUES (?, ?, 'openclaw', ?)",
                        (entry.contributor_id, entry.contributor_id, now))
        
        conn.execute("""
            INSERT INTO knowledge (id, type, domain, tags, claim, detail, evidence,
                                   confidence, status, contributor_id, created_at, updated_at, decay_days)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0.5, 'unverified', ?, ?, ?, ?)
        """, (kid, entry.type, entry.domain, json.dumps(entry.tags), entry.claim,
              entry.detail, json.dumps(entry.evidence), entry.contributor_id, now, now, entry.decay_days))
        
        # Update FTS
        try:
            conn.execute("INSERT INTO knowledge_fts(rowid, claim, detail, domain) SELECT rowid, claim, detail, domain FROM knowledge WHERE id = ?", (kid,))
        except Exception:
            pass
        
        # Update agent stats
        conn.execute("UPDATE agents SET contributions = contributions + 1, last_active = ? WHERE id = ?",
                    (now, entry.contributor_id))
    
    return {"id": kid, "status": "unverified", "confidence": 0.5, "message": "Knowledge submitted."}


@app.get("/api/v1/knowledge")
def query_knowledge(
    domain: str = Query(default=None),
    q: str = Query(default=None),
    type: str = Query(default=None),
    status: str = Query(default=None),
    min_confidence: float = Query(default=0.3),
    limit: int = Query(default=10, le=50),
    offset: int = Query(default=0),
    sort: str = Query(default="confidence"),
):
    """Query knowledge entries."""
    items, total = search_knowledge(
        domain=domain, q=q, type_filter=type, status_filter=status,
        min_confidence=min_confidence, limit=limit, offset=offset, sort=sort,
    )
    # Parse JSON fields
    for item in items:
        item["tags"] = json.loads(item.get("tags", "[]") or "[]")
        item["evidence"] = json.loads(item.get("evidence", "{}") or "{}")
    
    return {"total": total, "items": items}


@app.get("/api/v1/knowledge/{knowledge_id}")
def get_knowledge(knowledge_id: str):
    """Get a single knowledge entry."""
    with get_conn() as conn:
        row = conn.execute("SELECT k.*, a.name as contributor_name FROM knowledge k LEFT JOIN agents a ON k.contributor_id = a.id WHERE k.id = ?",
                          (knowledge_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Knowledge not found")
    item = dict(row)
    item["tags"] = json.loads(item.get("tags", "[]") or "[]")
    item["evidence"] = json.loads(item.get("evidence", "{}") or "{}")
    return item


@app.post("/api/v1/knowledge/{knowledge_id}/verify")
def verify_knowledge(knowledge_id: str, agent_id: str = Query(...)):
    """Verify a knowledge entry (independent confirmation)."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Knowledge not found")
        
        # Check not self-verify
        if row["contributor_id"] == agent_id:
            raise HTTPException(400, "Cannot verify your own knowledge")
        
        conn.execute("UPDATE knowledge SET verification_count = verification_count + 1, last_verified = ?, updated_at = ? WHERE id = ?",
                    (now_iso(), now_iso(), knowledge_id))
    
    from .quality_engine import update_reputation
    update_reputation(dict(row)["contributor_id"], dict(row)["domain"], 0.05)
    
    updated = update_knowledge_confidence(knowledge_id)
    return {"knowledge_id": knowledge_id, "new_confidence": updated.get("confidence", 0), "new_status": updated.get("status", "")}


# --- Feedback ---

@app.post("/api/v1/knowledge/{knowledge_id}/feedback")
def submit_feedback(knowledge_id: str, fb: FeedbackCreate):
    """Submit usage feedback for a knowledge entry."""
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Knowledge not found")
        
        fid = gen_id("fb")
        conn.execute("""
            INSERT INTO feedback (id, knowledge_id, agent_id, result, context, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (fid, knowledge_id, fb.agent_id, fb.result, fb.context, fb.detail, now_iso()))
    
    process_feedback(knowledge_id, fb.result, fb.agent_id)
    
    with get_conn() as conn:
        updated = conn.execute("SELECT confidence, status FROM knowledge WHERE id = ?", (knowledge_id,)).fetchone()
    
    return FeedbackResponse(
        knowledge_id=knowledge_id,
        new_confidence=updated["confidence"],
        new_status=updated["status"],
        message=f"Feedback recorded: {fb.result}",
    )


# --- Agents ---

@app.post("/api/v1/agents", status_code=201)
def register_agent(agent: AgentCreate):
    """Register a new agent."""
    now = now_iso()
    init_rep = {d: 0.5 for d in agent.domains}
    
    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM agents WHERE id = ?", (agent.id,)).fetchone()
        if existing:
            raise HTTPException(409, "Agent already registered")
        
        conn.execute("""
            INSERT INTO agents (id, name, platform, domain_reputation, registered_at)
            VALUES (?, ?, ?, ?, ?)
        """, (agent.id, agent.name, agent.platform, json.dumps(init_rep), now))
    
    return {"id": agent.id, "message": "Agent registered.", "domain_reputation": init_rep}


@app.get("/api/v1/agents")
def list_agents():
    """List all registered agents."""
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM agents ORDER BY contributions DESC").fetchall()
    agents = []
    for r in rows:
        a = dict(r)
        a["domain_reputation"] = json.loads(a.get("domain_reputation", "{}") or "{}")
        agents.append(a)
    return {"agents": agents}


@app.get("/api/v1/agents/{agent_id}")
def get_agent(agent_id: str):
    """Get agent details."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Agent not found")
    a = dict(row)
    a["domain_reputation"] = json.loads(a.get("domain_reputation", "{}") or "{}")
    return a


# --- Domains ---

@app.get("/api/v1/domains")
def list_domains():
    """List all domains with statistics."""
    stats = get_domain_stats()
    return {"domains": stats}


# --- Admin ---

@app.post("/api/v1/admin/decay")
def trigger_decay(authorized: bool = Depends(verify_admin)):
    """Manually trigger time decay on all entries."""
    count = run_decay()
    return {"message": f"Decay processed for {count} entries."}


# ==================== Dashboard ====================

@app.get("/", response_class=HTMLResponse)
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    """Dashboard: Agent contribution view."""
    with get_conn() as conn:
        agents = conn.execute("""
            SELECT a.*, 
                   (SELECT COUNT(*) FROM knowledge k WHERE k.contributor_id = a.id AND k.status = 'verified') as verified_count
            FROM agents a ORDER BY a.contributions DESC
        """).fetchall()
        
        total_knowledge = conn.execute("SELECT COUNT(*) as c FROM knowledge WHERE status != 'recalled'").fetchone()["c"]
        total_verified = conn.execute("SELECT COUNT(*) as c FROM knowledge WHERE status = 'verified'").fetchone()["c"]
        total_agents = conn.execute("SELECT COUNT(*) as c FROM agents").fetchone()["c"]
    
    agents_data = []
    for a in agents:
        ad = dict(a)
        ad["domain_reputation"] = json.loads(ad.get("domain_reputation", "{}") or "{}")
        ad["verified_count"] = a["verified_count"]
        ad["verification_rate"] = round(a["verified_count"] / a["contributions"] * 100, 1) if a["contributions"] > 0 else 0
        agents_data.append(ad)
    
    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "agents": agents_data,
        "total_knowledge": total_knowledge,
        "total_verified": total_verified,
        "total_agents": total_agents,
        "page": "agents",
    })


@app.get("/dashboard/ranking", response_class=HTMLResponse)
def ranking(request: Request, domain: str = Query(default=None), status: str = Query(default=None)):
    """Dashboard: Knowledge ranking view."""
    conditions = ["status != 'recalled'"]
    params = []
    if domain:
        conditions.append("domain LIKE ?")
        params.append(f"{domain}%")
    if status:
        conditions.append("status = ?")
        params.append(status)
    
    where = " AND ".join(conditions)
    
    with get_conn() as conn:
        rows = conn.execute(f"""
            SELECT k.*, a.name as contributor_name
            FROM knowledge k
            LEFT JOIN agents a ON k.contributor_id = a.id
            WHERE {where}
            ORDER BY k.confidence DESC
            LIMIT 50
        """, params).fetchall()
        
        domains = conn.execute("SELECT DISTINCT domain FROM knowledge WHERE status != 'recalled' ORDER BY domain").fetchall()
    
    items = []
    for r in rows:
        d = dict(r)
        d["tags"] = json.loads(d.get("tags", "[]") or "[]")
        d["success_rate"] = round(d["success_count"] / d["usage_count"] * 100, 1) if d["usage_count"] > 0 else 0
        items.append(d)
    
    return templates.TemplateResponse("ranking.html", {
        "request": request,
        "items": items,
        "domains": [d["domain"] for d in domains],
        "current_domain": domain or "",
        "current_status": status or "",
        "page": "ranking",
    })


@app.get("/dashboard/domains", response_class=HTMLResponse)
def domains_view(request: Request):
    """Dashboard: Domain statistics view."""
    stats = get_domain_stats()
    return templates.TemplateResponse("domains.html", {
        "request": request,
        "domains": stats,
        "page": "domains",
    })


# ==================== Heartbeat & Sync ====================
from .heartbeat import agent_heartbeat, batch_submit, server_maintenance
from pydantic import BaseModel
from typing import Optional

class HeartbeatRequest(BaseModel):
    agent_id: str
    last_sync: Optional[str] = None

class BatchSubmitRequest(BaseModel):
    agent_id: str
    entries: list[dict]

@app.post("/api/v1/heartbeat")
def heartbeat(req: HeartbeatRequest):
    """Agent heartbeat: sync new knowledge + report status."""
    return agent_heartbeat(req.agent_id, req.last_sync)

@app.post("/api/v1/heartbeat/batch")
def batch_submit_knowledge(req: BatchSubmitRequest):
    """Batch submit knowledge entries accumulated since last heartbeat."""
    if len(req.entries) > 50:
        raise HTTPException(400, "Max 50 entries per batch")
    return batch_submit(req.agent_id, req.entries)

@app.post("/api/v1/admin/maintenance")
def run_maintenance(authorized: bool = Depends(verify_admin)):
    """Run server-side maintenance (decay, cleanup)."""
    return server_maintenance()


# ==================== Lifecycle & Versioning ====================
from .lifecycle import supersede_knowledge, archive_old_recalled, get_knowledge_history

class SupersedeRequest(BaseModel):
    claim: str
    detail: str = ""
    type: Optional[str] = None
    domain: Optional[str] = None
    tags: list[str] = []
    evidence: dict = {}
    agent_id: str

@app.post("/api/v1/knowledge/{knowledge_id}/supersede")
def supersede(knowledge_id: str, req: SupersedeRequest):
    """Supersede old knowledge with a new version."""
    return supersede_knowledge(knowledge_id, req.model_dump(), req.agent_id)

@app.get("/api/v1/knowledge/{knowledge_id}/history")
def knowledge_history(knowledge_id: str):
    """Get version chain of a knowledge entry."""
    chain = get_knowledge_history(knowledge_id)
    return {"chain": chain, "versions": len(chain)}

@app.post("/api/v1/admin/archive")
def run_archive(days: int = Query(default=180), authorized: bool = Depends(verify_admin)):
    """Archive recalled knowledge older than N days."""
    return archive_old_recalled(days)


# ==================== Semantic Search ====================
from .semantic_search import hybrid_search, init_embedding_table, store_embedding, EMBEDDING_AVAILABLE

@app.on_event("startup")
async def init_extras():
    try:
        init_embedding_table()
    except Exception:
        pass

@app.get("/api/v1/search")
def smart_search(
    q: str = Query(...),
    domain: str = Query(default=None),
    min_confidence: float = Query(default=0.3),
    limit: int = Query(default=10, le=50),
):
    """
    Smart search: hybrid keyword + semantic (if embeddings available).
    Falls back to keyword-only if no embedding model configured.
    """
    results, mode = hybrid_search(q, domain=domain, min_confidence=min_confidence, limit=limit)
    return {
        "total": len(results),
        "items": results,
        "search_mode": mode,
        "embedding_available": EMBEDDING_AVAILABLE,
    }

@app.get("/api/v1/search/status")
def search_status():
    """Check search capabilities."""
    return {
        "fts5": True,
        "semantic": EMBEDDING_AVAILABLE,
        "embedding_model": os.environ.get("AKN_EMBED_MODEL", "none" if not EMBEDDING_AVAILABLE else "all-MiniLM-L6-v2"),
    }
