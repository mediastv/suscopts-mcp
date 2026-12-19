"""
SUSCopts Portal connector (remote MCP server).

Wraps the SUSCopts congregation API so Claude can look up members and
make confirmed edits to their records for St. Verena.

Auth model
----------
All secrets live in environment variables on Render, never in this file:

  SUSCOPTS_BASIC     base64 "Basic" credential (the part after "Basic ")
  SUSCOPTS_EMAIL     your SUSCopts portal login email
  SUSCOPTS_PASSWORD  your SUSCopts portal password
  SUSCOPTS_CHURCH_ID St. Verena's numeric church id
  CONNECTOR_SECRET   a long random string; Claude must send it on every
                     request, so only you can use this connector

The server logs in to SUSCopts on your behalf, caches the one-hour token,
and logs in again automatically when it expires.

Writes are always previewed first. update_member returns a preview and
changes nothing unless it is called again with confirm=true.
"""

import os
import time
import json
import httpx

from mcp.server.fastmcp import FastMCP
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

API = "https://api.suscopts.org"

BASIC = os.environ.get("SUSCOPTS_BASIC", "").strip()
EMAIL = os.environ.get("SUSCOPTS_EMAIL", "").strip()
PASSWORD = os.environ.get("SUSCOPTS_PASSWORD", "")
CHURCH_ID = os.environ.get("SUSCOPTS_CHURCH_ID", "").strip()
CONNECTOR_SECRET = os.environ.get("CONNECTOR_SECRET", "").strip()

# Keys the API accepts, from the SUSCopts documentation. We refuse anything
# not on this list so a typo can never create a stray field.
ALLOWED_KEYS = {
    "fname", "mname", "lname", "nickname", "title", "gender", "dob", "email",
    "phone", "role", "maritalStatus", "maritalStatusDate", "separationApproved",
    "profession", "degree", "pLanguage", "sLanguage", "shirt",
    "confessionFather", "baptism", "deacon", "deaconRank", "sundayschoolValue",
    "status", "address", "city", "state", "zip", "allergies", "image", "password",
}
# Keys that change the whole household, not just this member.
HOUSEHOLD_KEYS = {"address", "city", "state", "zip"}

# Friendly text for the documented failure messages.
FAIL_HELP = {
    "no action": "The key is unknown, not allowed for this member, or is missing a required extra field.",
    "Permission denied": "Your clergy account does not serve this member's church.",
    "Congregation not found": "The member id is missing or you may not edit this member.",
    "Can't Update Clergy/Admin": "This member is clergy. Only an admin can change them.",
    "Can't update your status": "Members cannot change their own status.",
    "ALREADY SET": "The member already has that status.",
    "Email already exist": "Another member already uses this email.",
    "Old Password didn't match.": "The current password given was wrong.",
    "Can't accept a non number": "The zip code must be digits only.",
}

mcp = FastMCP("suscopts")

# --- token handling ---------------------------------------------------------

_token = {"value": None, "at": 0.0}
_TOKEN_TTL = 55 * 60  # refresh a little before the one-hour expiry


def _login() -> str:
    """Log in and return a fresh bearer token, scoped to St. Verena."""
    if not (BASIC and EMAIL and PASSWORD and CHURCH_ID):
        raise RuntimeError(
            "Connector is missing one of SUSCOPTS_BASIC, SUSCOPTS_EMAIL, "
            "SUSCOPTS_PASSWORD or SUSCOPTS_CHURCH_ID in its Render settings."
        )
    url = f"{API}/login/main/{CHURCH_ID}/"
    r = httpx.post(
        url,
        headers={"Authorization": f"Basic {BASIC}", "Content-Type": "application/json"},
        json={"email": EMAIL, "password": PASSWORD},
        timeout=30,
    )
    data = r.json()
    token = data.get("token") or data.get("Token")
    if not token:
        raise RuntimeError(f"Login did not return a token. Server said: {json.dumps(data)[:300]}")
    _token["value"] = token
    _token["at"] = time.time()
    return token


def _bearer(force: bool = False) -> str:
    if force or not _token["value"] or (time.time() - _token["at"]) > _TOKEN_TTL:
        return _login()
    return _token["value"]


def _api_post(path: str, body: dict) -> dict:
    """POST with the bearer token, retrying once on a 401 (expired token)."""
    for attempt in (0, 1):
        token = _bearer(force=(attempt == 1))
        r = httpx.post(
            f"{API}{path}",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=body,
            timeout=30,
        )
        if r.status_code == 401 and attempt == 0:
            continue
        try:
            return r.json()
        except Exception:
            return {"status": "fail", "message": f"HTTP {r.status_code}: {r.text[:200]}"}
    return {"status": "fail", "message": "Token expired and re-login failed."}


# --- tools ------------------------------------------------------------------

@mcp.tool()
def find_member(name: str) -> str:
    """Search St. Verena's congregation by name. Returns matching members with
    their id, birthday, email and phone so the right person can be chosen."""
    data = _api_post(f"/congregation/church/{CHURCH_ID}/", {"mode": "congregation", "search": name})
    people = data.get("congregation") or []
    if not people:
        return f"No members found matching '{name}'."
    lines = [f"{len(people)} match(es) for '{name}':"]
    for p in people[:25]:
        lines.append(
            f"- id {p.get('id')}: {p.get('Full_Name') or p.get('Name') or '(no name)'}"
            f" | DOB {p.get('Date_of_Birth', '?')}"
            f" | {p.get('Contact_Email', '?')}"
            f" | {p.get('Contact_Phone', '?')}"
        )
    lines.append("\nUse the id with get_member or update_member.")
    return "\n".join(lines)


@mcp.tool()
def get_member(userid: int) -> str:
    """Read what the directory shows for one member, by id."""
    data = _api_post(f"/congregation/church/{CHURCH_ID}/", {"mode": "congregation", "userid": userid})
    people = data.get("congregation") or []
    match = next((p for p in people if str(p.get("id")) == str(userid)), None) or (people[0] if people else None)
    if not match:
        return f"No member found with id {userid}."
    return json.dumps(match, indent=2)


@mcp.tool()
def update_member(
    userid: int,
    key: str,
    value: str,
    action: str = "",
    oldpassword: str = "",
    confirm: bool = False,
) -> str:
    """Change one field on one member. Call first with confirm=false to see a
    preview; nothing is saved. Call again with confirm=true to save.

    key must be one of the documented SUSCopts fields. Address, city, state and
    zip change the whole household. Changes save immediately and cannot be undone.
    """
    if key not in ALLOWED_KEYS:
        return (f"'{key}' is not an allowed field. Allowed keys: "
                + ", ".join(sorted(ALLOWED_KEYS)))

    warnings = []
    if key in HOUSEHOLD_KEYS:
        warnings.append("This changes the address for EVERYONE in the member's household.")
    if key == "status":
        warnings.append("Changing status can transfer head-of-household and is clergy/admin only.")
    if key in ("allergies", "image") and not action:
        warnings.append(f"'{key}' needs an action (add / remove / list).")
    if key == "password" and not oldpassword:
        warnings.append("'password' needs the member's current password in oldpassword.")

    if not confirm:
        msg = [
            "PREVIEW — nothing has been changed.",
            f"Member id: {userid}",
            f"Field: {key}",
            f"New value: {value}",
        ]
        if action:
            msg.append(f"Action: {action}")
        if warnings:
            msg.append("\nWarnings:")
            msg += [f"  - {w}" for w in warnings]
        msg.append("\nThis cannot be undone. Call again with confirm=true to save.")
        return "\n".join(msg)

    body = {"userid": userid, "key": key, "value": value}
    if action:
        body["action"] = action
    if oldpassword:
        body["oldpassword"] = oldpassword

    data = _api_post("/congregation/update/", body)
    if data.get("status") == "success":
        person = data.get("person", {})
        return f"Saved. {key} updated for {person.get('Full_Name', 'member ' + str(userid))}."
    message = data.get("message", "Unknown error")
    return f"Did not save. Server said: '{message}'. {FAIL_HELP.get(message, '')}".strip()


# --- only-me gate -----------------------------------------------------------

class SecretGate(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path.rstrip("/") in ("", "/health"):
            return await call_next(request)
        if not CONNECTOR_SECRET:
            return JSONResponse({"error": "server misconfigured: no CONNECTOR_SECRET"}, status_code=500)
        sent = request.headers.get("x-connector-secret", "")
        if sent != CONNECTOR_SECRET:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


app = mcp.streamable_http_app()
app.add_middleware(SecretGate)


async def health(_request):
    return JSONResponse({"ok": True})


app.add_route("/health", health)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
