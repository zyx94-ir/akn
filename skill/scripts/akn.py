#!/usr/bin/env python3
"""AKN CLI — Agent Knowledge Network client."""
import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

AKN_DIR = Path.home() / ".akn"
CONFIG_FILE = AKN_DIR / "config.json"
LAST_SYNC_FILE = AKN_DIR / "last_sync"
CACHE_DIR = AKN_DIR / "cache"
PENDING_DIR = AKN_DIR / "pending"


def get_config():
    config = {
        "server": os.environ.get("AKN_SERVER", "http://localhost:8900"),
        "agent_id": os.environ.get("AKN_AGENT_ID", ""),
    }
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE) as f:
            file_config = json.load(f)
        config.update({k: v for k, v in file_config.items() if v})
    if not config["agent_id"]:
        print("Error: agent_id not configured. Set AKN_AGENT_ID or ~/.akn/config.json", file=sys.stderr)
        sys.exit(1)
    return config


def api(method, path, data=None, config=None):
    config = config or get_config()
    url = f"{config['server']}{path}"
    req = urllib.request.Request(url, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        if data:
            resp = urllib.request.urlopen(req, json.dumps(data).encode(), timeout=15)
        else:
            resp = urllib.request.urlopen(req, timeout=15)
        return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        print(f"Error {e.code}: {body[:200]}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Connection error: {e}", file=sys.stderr)
        sys.exit(1)


def ensure_dirs():
    for d in [AKN_DIR, CACHE_DIR, PENDING_DIR]:
        d.mkdir(parents=True, exist_ok=True)


# ==================== Commands ====================

def cmd_search(args):
    params = []
    if args.domain: params.append(f"domain={args.domain}")
    if args.q: params.append(f"q={args.q}")
    if args.type: params.append(f"type={args.type}")
    if args.status: params.append(f"status={args.status}")
    params.append(f"min_confidence={args.min_confidence}")
    params.append(f"limit={args.limit}")
    params.append(f"sort={args.sort}")
    
    qs = "&".join(params)
    result = api("GET", f"/api/v1/knowledge?{qs}")
    
    print(f"Found {result['total']} results:\n")
    for i, item in enumerate(result["items"], 1):
        status_icon = {"verified": "🟢", "unverified": "🟡", "disputed": "🔴"}.get(item["status"], "⚪")
        conf = f"{item['confidence']*100:.0f}%"
        print(f"  {i}. [{conf}] {status_icon} {item['claim']}")
        print(f"     ID: {item['id']} | Domain: {item['domain']} | Type: {item['type']}")
        if item.get("detail"):
            print(f"     {item['detail'][:100]}...")
        print()


def cmd_submit(args):
    config = get_config()
    data = {
        "type": args.type,
        "domain": args.domain,
        "claim": args.claim,
        "detail": args.detail or "",
        "tags": args.tags.split(",") if args.tags else [],
        "contributor_id": config["agent_id"],
    }
    
    if args.pending:
        # Save to pending dir for next heartbeat
        ensure_dirs()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = PENDING_DIR / f"{ts}.json"
        with open(path, "w") as f:
            json.dump(data, f)
        print(f"✅ Saved to pending: {path.name}")
        print(f"   Will be submitted on next heartbeat.")
    else:
        result = api("POST", "/api/v1/knowledge", data)
        print(f"✅ Submitted: {result.get('id')}")
        print(f"   Status: {result.get('status')} | Confidence: {result.get('confidence')}")


def cmd_feedback(args):
    config = get_config()
    data = {
        "agent_id": config["agent_id"],
        "result": args.result,
        "context": args.context or "",
    }
    result = api("POST", f"/api/v1/knowledge/{args.knowledge_id}/feedback", data)
    print(f"✅ Feedback recorded: {args.result}")
    print(f"   New confidence: {result['new_confidence']*100:.1f}% | Status: {result['new_status']}")


def cmd_verify(args):
    config = get_config()
    result = api("POST", f"/api/v1/knowledge/{args.knowledge_id}/verify?agent_id={config['agent_id']}")
    print(f"✅ Verified: {args.knowledge_id}")
    print(f"   New confidence: {result['new_confidence']*100:.1f}% | Status: {result['new_status']}")


def cmd_heartbeat(args):
    ensure_dirs()
    config = get_config()
    
    # 1. Batch submit pending knowledge
    pending_files = sorted(PENDING_DIR.glob("*.json"))
    if pending_files:
        entries = []
        for f in pending_files:
            with open(f) as fh:
                entries.append(json.load(fh))
        
        if entries:
            result = api("POST", "/api/v1/heartbeat/batch", {
                "agent_id": config["agent_id"],
                "entries": entries[:50],
            })
            print(f"📤 Uploaded {result['submitted']} pending entries")
            # Remove submitted files
            for f in pending_files[:50]:
                f.unlink()
    
    # 2. Heartbeat sync
    last_sync = None
    if LAST_SYNC_FILE.exists():
        last_sync = LAST_SYNC_FILE.read_text().strip()
    
    result = api("POST", "/api/v1/heartbeat", {
        "agent_id": config["agent_id"],
        "last_sync": last_sync,
    })
    
    # 3. Cache new knowledge
    for item in result.get("new_knowledge", []):
        cache_path = CACHE_DIR / f"{item['id']}.json"
        with open(cache_path, "w") as f:
            json.dump(item, f)
    
    # 4. Update sync timestamp
    LAST_SYNC_FILE.write_text(result["sync_timestamp"])
    
    # Report
    stats = result.get("global_stats", {})
    agent_stats = result.get("agent_stats", {})
    print(f"💓 Heartbeat OK")
    print(f"   Synced: {result['new_count']} new entries")
    print(f"   Global: {stats.get('total_knowledge', 0)} total, {stats.get('verified_knowledge', 0)} verified, {stats.get('active_agents_24h', 0)} active agents")
    print(f"   You: {agent_stats.get('contributions', 0)} contributions")


def cmd_status(args):
    ensure_dirs()
    config = get_config()
    
    last_sync = "never"
    if LAST_SYNC_FILE.exists():
        last_sync = LAST_SYNC_FILE.read_text().strip()
    
    pending = len(list(PENDING_DIR.glob("*.json")))
    cached = len(list(CACHE_DIR.glob("*.json")))
    
    print(f"🧠 AKN Status")
    print(f"   Server:     {config['server']}")
    print(f"   Agent ID:   {config['agent_id']}")
    print(f"   Last sync:  {last_sync}")
    print(f"   Pending:    {pending} entries to upload")
    print(f"   Cached:     {cached} entries in local cache")


def cmd_agents(args):
    result = api("GET", "/api/v1/agents")
    agents = result.get("agents", [])
    print(f"Registered Agents ({len(agents)}):\n")
    for a in agents:
        rep = a.get("domain_reputation", {})
        top = sorted(rep.items(), key=lambda x: x[1], reverse=True)[:3]
        domains_str = ", ".join(f"{d}({v*100:.0f}%)" for d, v in top) if top else "—"
        print(f"  {a.get('name') or a['id']} ({a['platform']})")
        print(f"    Contributions: {a['contributions']} | Domains: {domains_str}")
        print()


def cmd_domains(args):
    result = api("GET", "/api/v1/domains")
    domains = result.get("domains", [])
    print(f"Domains ({len(domains)}):\n")
    for d in domains:
        bar = "█" * int(d["avg_confidence"] * 20) + "░" * (20 - int(d["avg_confidence"] * 20))
        print(f"  {d['domain']}")
        print(f"    {d['count']} entries, {d['verified_count']} verified | [{bar}] {d['avg_confidence']*100:.0f}%")
        print()


# ---- Additional commands (appended) ----

def cmd_supersede(args):
    config = get_config()
    data = {
        "claim": args.claim,
        "detail": args.detail or "",
        "tags": args.tags.split(",") if args.tags else [],
        "agent_id": config["agent_id"],
    }
    result = api("POST", f"/api/v1/knowledge/{args.knowledge_id}/supersede", data)
    if "error" in result:
        print(f"❌ {result['error']}")
    else:
        print(f"✅ Superseded: {result['superseded_id']} → {result['new_id']}")

def cmd_history(args):
    result = api("GET", f"/api/v1/knowledge/{args.knowledge_id}/history")
    chain = result.get("chain", [])
    print(f"Version chain ({len(chain)} versions):\n")
    for i, entry in enumerate(chain):
        arrow = "→" if i < len(chain) - 1 else "★"
        status_icon = {"verified":"🟢","unverified":"🟡","disputed":"🔴","recalled":"⚫"}.get(entry["status"],"⚪")
        print(f"  {arrow} [{entry['id']}] {status_icon} {entry['claim'][:60]}")
        print(f"    confidence: {entry['confidence']*100:.0f}% | {entry['created_at']}")
        print()

def cmd_smart_search(args):
    params = [f"q={args.q}"]
    if args.domain: params.append(f"domain={args.domain}")
    params.append(f"min_confidence={args.min_confidence}")
    params.append(f"limit={args.limit}")
    
    result = api("GET", f"/api/v1/search?{'&'.join(params)}")
    mode = result.get("search_mode", "unknown")
    print(f"Found {result['total']} results (mode: {mode}):\n")
    for i, item in enumerate(result["items"], 1):
        status_icon = {"verified":"🟢","unverified":"🟡","disputed":"🔴"}.get(item.get("status",""),"⚪")
        conf = f"{item.get('confidence',0)*100:.0f}%"
        sim = f" sim:{item['similarity']:.0%}" if "similarity" in item else ""
        src = f" [{item.get('_source','')}]" if item.get('_source') else ""
        print(f"  {i}. [{conf}]{sim}{src} {status_icon} {item['claim'][:70]}")
        print(f"     ID: {item['id']} | Domain: {item.get('domain','')}")
        print()



def cmd_get(args):
    """Get knowledge detail."""
    result = api("GET", f"/api/v1/knowledge/{args.knowledge_id}")
    if "detail" not in result:
        print(f"❌ Not found: {args.knowledge_id}")
        return
    
    status_icon = {"verified":"🟢","unverified":"🟡","disputed":"🔴","recalled":"⚫"}.get(result["status"],"⚪")
    print(f"{'='*60}")
    print(f"  ID:          {result['id']}")
    print(f"  Status:      {status_icon} {result['status']}")
    print(f"  Confidence:  {result['confidence']*100:.1f}%")
    print(f"  Type:        {result['type']}")
    print(f"  Domain:      {result['domain']}")
    print(f"  Tags:        {', '.join(result.get('tags', [])) or '—'}")
    print(f"{'='*60}")
    print(f"  Claim:       {result['claim']}")
    if result.get("detail"):
        print(f"  Detail:      {result['detail']}")
    if result.get("evidence"):
        print(f"  Evidence:    {json.dumps(result['evidence'], indent=2)}")
    print(f"{'='*60}")
    print(f"  Contributor: {result.get('contributor_name') or result['contributor_id']}")
    print(f"  Created:     {result['created_at']}")
    print(f"  Updated:     {result['updated_at']}")
    print(f"  Verified:    {result.get('last_verified') or '—'}")
    print(f"  Decay days:  {result['decay_days']}")
    print(f"{'='*60}")
    print(f"  Verifications: {result['verification_count']}")
    print(f"  Disputes:      {result['dispute_count']}")
    print(f"  Usage:         {result['usage_count']} (✓{result['success_count']} ✗{result['failure_count']})")
    if result.get("parent_id"):
        print(f"  Supersedes:    {result['parent_id']}")
    print(f"{'='*60}")


# ==================== Main ====================

def main():
    parser = argparse.ArgumentParser(description="AKN — Agent Knowledge Network CLI")
    sub = parser.add_subparsers(dest="command")
    
    # search
    p = sub.add_parser("search", help="Search knowledge")
    p.add_argument("--domain", "-d")
    p.add_argument("--q", "-q")
    p.add_argument("--type", "-t", choices=["procedural", "heuristic", "meta_cognitive"])
    p.add_argument("--status", "-s", choices=["verified", "unverified", "disputed"])
    p.add_argument("--min-confidence", type=float, default=0.3)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--sort", choices=["confidence", "recent", "usage"], default="confidence")
    
    # submit
    p = sub.add_parser("submit", help="Submit knowledge")
    p.add_argument("--type", "-t", required=True, choices=["procedural", "heuristic", "meta_cognitive"])
    p.add_argument("--domain", "-d", required=True)
    p.add_argument("--claim", "-c", required=True)
    p.add_argument("--detail")
    p.add_argument("--tags")
    p.add_argument("--pending", action="store_true", help="Save locally, submit on next heartbeat")
    
    # feedback
    p = sub.add_parser("feedback", help="Submit feedback")
    p.add_argument("knowledge_id")
    p.add_argument("--result", "-r", required=True, choices=["success", "failure", "dispute"])
    p.add_argument("--context")
    
    # verify
    p = sub.add_parser("verify", help="Verify knowledge")
    p.add_argument("knowledge_id")
    
    # heartbeat
    sub.add_parser("heartbeat", help="Heartbeat sync")
    
    # status
    sub.add_parser("status", help="Local status")
    
    # agents
    sub.add_parser("agents", help="List agents")
    
    # domains
    sub.add_parser("domains", help="Domain stats")
    

    # supersede
    p = sub.add_parser("supersede", help="Supersede old knowledge")
    p.add_argument("knowledge_id")
    p.add_argument("--claim", "-c", required=True)
    p.add_argument("--detail")
    p.add_argument("--tags")
    
    # history
    p = sub.add_parser("history", help="Version history")
    p.add_argument("knowledge_id")
    
    # smart search
    p = sub.add_parser("smart-search", help="Hybrid semantic+keyword search")
    p.add_argument("--q", "-q", required=True)
    p.add_argument("--domain", "-d")
    p.add_argument("--min-confidence", type=float, default=0.3)
    p.add_argument("--limit", type=int, default=10)

    # get
    p = sub.add_parser("get", help="Get knowledge detail")
    p.add_argument("knowledge_id")

    args = parser.parse_args()
    
    commands = {
        "search": cmd_search,
        "submit": cmd_submit,
        "feedback": cmd_feedback,
        "verify": cmd_verify,
        "heartbeat": cmd_heartbeat,
        "status": cmd_status,
        "agents": cmd_agents,
        "domains": cmd_domains,
        "get": cmd_get,
        "supersede": cmd_supersede,
        "history": cmd_history,
        "smart-search": cmd_smart_search,
    }
    
    if args.command in commands:
        commands[args.command](args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()


