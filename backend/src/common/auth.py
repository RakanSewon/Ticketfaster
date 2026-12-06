"""Shared Cognito JWT claim extraction and authorization helpers."""

from typing import Any


def get_jwt_claims(event: dict[str, Any]) -> dict[str, Any]:
    """Extract JWT claims from an API Gateway HTTP API v2.0 authorizer context."""
    request_ctx = event.get("requestContext") or {}
    authorizer = request_ctx.get("authorizer") or {}
    jwt_ctx = authorizer.get("jwt") or {}
    claims = jwt_ctx.get("claims")
    return claims if isinstance(claims, dict) else {}


def get_user_id(claims: dict[str, Any]) -> str | None:
    """Return the Cognito user subject ('sub') from JWT claims."""
    sub = claims.get("sub")
    return str(sub) if sub else None


def get_user_groups(claims: dict[str, Any]) -> set[str]:
    """Parse 'cognito:groups' claim whether formatted as a list or string."""
    raw_groups = claims.get("cognito:groups")
    if isinstance(raw_groups, list):
        return {str(g).strip() for g in raw_groups if str(g).strip()}
    if isinstance(raw_groups, str):
        cleaned = raw_groups.strip().strip("[]")
        if not cleaned:
            return set()
        parts = cleaned.replace(",", " ").split()
        return {part.strip().strip("\"'") for part in parts if part.strip()}
    return set()


def is_admin(claims: dict[str, Any]) -> bool:
    """Return True if the JWT claims belong to the Cognito 'Admin' group."""
    return "Admin" in get_user_groups(claims)
