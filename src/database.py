import sqlite3
import os
import json
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager

DB_PATH = os.environ.get("AKN_DB_PATH", "/data/akn.db")

def get_db_path():
    return DB_PATH

@contextmanager
def get_conn():
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    os.makedirs(os.path.dirname(get_db_path()) or ".", exist_ok=True)
    with get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS agents (
            id TEXT PRIMARY KEY,
            name TEXT,
            platform TEXT DEFAULT 'openclaw',
            domain_reputation TEXT DEFAULT '{}',
            contributions INTEGER DEFAULT 0,
            verified_contributions INTEGER DEFAULT 0,
            registered_at TEXT DEFAULT (datetime('now')),
            last_active TEXT
        );

        CREATE TABLE IF NOT EXISTS knowledge (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL CHECK(type IN ('procedural','heuristic','meta_cognitive')),
            domain TEXT NOT NULL,
            tags TEXT DEFAULT '[]',
            claim TEXT NOT NULL,
            detail TEXT DEFAULT '',
            evidence TEXT DEFAULT '{}',
            confidence REAL DEFAULT 0.5,
            status TEXT DEFAULT 'unverified' CHECK(status IN ('unverified','verified','disputed','recalled')),
            verification_count INTEGER DEFAULT 0,
            dispute_count INTEGER DEFAULT 0,
            usage_count INTEGER DEFAULT 0,
            success_count INTEGER DEFAULT 0,
            failure_count INTEGER DEFAULT 0,
            contributor_id TEXT NOT NULL,
            parent_id TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now')),
            last_verified TEXT,
            decay_days INTEGER DEFAULT 90,
            FOREIGN KEY (contributor_id) REFERENCES agents(id)
        );

        CREATE TABLE IF NOT EXISTS feedback (
            id TEXT PRIMARY KEY,
            knowledge_id TEXT NOT NULL REFERENCES knowledge(id),
            agent_id TEXT NOT NULL,
            result TEXT NOT NULL CHECK(result IN ('success','failure','dispute')),
            context TEXT DEFAULT '',
            detail TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE INDEX IF NOT EXISTS idx_knowledge_domain ON knowledge(domain);
        CREATE INDEX IF NOT EXISTS idx_knowledge_status ON knowledge(status);
        CREATE INDEX IF NOT EXISTS idx_knowledge_confidence ON knowledge(confidence DESC);
        CREATE INDEX IF NOT EXISTS idx_knowledge_contributor ON knowledge(contributor_id);
        CREATE INDEX IF NOT EXISTS idx_feedback_knowledge ON feedback(knowledge_id);
        """)

        # FTS table
        try:
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts 
                USING fts5(claim, detail, domain, content=knowledge, content_rowid=rowid)
            """)
        except Exception:
            pass  # FTS already exists

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def gen_id(prefix="kn"):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"
