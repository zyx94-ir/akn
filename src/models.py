from pydantic import BaseModel, Field
from typing import Optional, Literal
from datetime import datetime

# === Knowledge ===
class KnowledgeCreate(BaseModel):
    type: Literal["procedural", "heuristic", "meta_cognitive"]
    domain: str
    tags: list[str] = []
    claim: str
    detail: str = ""
    evidence: dict = {}
    decay_days: int = 90
    contributor_id: str

class KnowledgeResponse(BaseModel):
    id: str
    type: str
    domain: str
    tags: list[str]
    claim: str
    detail: str
    evidence: dict
    confidence: float
    status: str
    verification_count: int
    dispute_count: int
    usage_count: int
    success_count: int
    failure_count: int
    contributor_id: str
    parent_id: Optional[str] = None
    created_at: str
    updated_at: str
    last_verified: Optional[str] = None
    decay_days: int

class KnowledgeQuery(BaseModel):
    domain: Optional[str] = None
    q: Optional[str] = None
    type: Optional[str] = None
    status: Optional[str] = None
    min_confidence: float = 0.3
    limit: int = 10
    offset: int = 0
    sort: Literal["confidence", "recent", "usage"] = "confidence"

# === Feedback ===
class FeedbackCreate(BaseModel):
    agent_id: str
    result: Literal["success", "failure", "dispute"]
    context: str = ""
    detail: str = ""

class FeedbackResponse(BaseModel):
    knowledge_id: str
    new_confidence: float
    new_status: str
    message: str

# === Agent ===
class AgentCreate(BaseModel):
    id: str
    name: str = ""
    platform: str = "openclaw"
    domains: list[str] = []

class AgentResponse(BaseModel):
    id: str
    name: str
    platform: str
    domain_reputation: dict
    contributions: int
    verified_contributions: int
    registered_at: str
    last_active: Optional[str] = None

# === Domain ===
class DomainStats(BaseModel):
    domain: str
    count: int
    avg_confidence: float
    verified_count: int
