"""Simple token-based auth for admin operations."""
import os
from fastapi import Header, HTTPException

ADMIN_TOKEN = os.environ.get("AKN_ADMIN_TOKEN", "")

def verify_admin(authorization: str = Header(default="")):
    """Verify admin token. Skip if no token configured."""
    if not ADMIN_TOKEN:
        return True
    token = authorization.replace("Bearer ", "")
    if token != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid admin token")
    return True
