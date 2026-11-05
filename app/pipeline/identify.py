"""Works out who signed up. Every failure here degrades; none of them stop the pipeline."""

from __future__ import annotations

from typing import Any

from app import db
from app.crustdata.client import (
    BudgetExceeded,
    CrustdataClient,
    CrustdataError,
    PermissionDenied,
    RunContext,
)
from app.models import Company, Person
from app.pipeline.gates import Email

GENERIC_LOCALS = {"info", "hello", "hi", "contact", "admin", "team", "support", "sales", "founders", "dev", "test"}


def dig(obj: Any, *path: str | int, default: Any = None) -> Any:
    """Walks nested data. Unexpected shapes give the default instead of raising."""
    for key in path:
        if isinstance(key, int):
            if not isinstance(obj, list) or len(obj) <= key:
                return default
            obj = obj[key]
        else:
            if isinstance(obj, list):  # `current` is an object in some responses, a list in others.
                obj = obj[0] if obj else None
            if not isinstance(obj, dict) or key not in obj:
                return default
            obj = obj[key]
    return default if obj is None else obj


def _person_from(data: dict[str, Any], *, confidence: float, method: str) -> Person:
    profile = data.get("basic_profile") or {}
    return Person(
        status="matched",
        confidence=float(confidence or 0),
        person_id=data.get("crustdata_person_id"),
        name=profile.get("name") or profile.get("professional_network_name") or "",
        headline=profile.get("headline") or "",
        title=profile.get("current_title") or "",
        department=dig(profile, "normalized_title", "department", default=""),
        city=dig(profile, "location", "city", default=""),
        country=dig(profile, "location", "country", default=""),
        profile_url=dig(data, "social_handles", "professional_network_identifier", "profile_url", default=""),
        # Identify puts this at the top level; search nests it under metadata.
        updated_at=str(data.get("updated_at") or dig(data, "metadata", "updated_at", default="")),
        match_method=method,
    )


async def resolve_person(client: CrustdataClient, ctx: RunContext, email: Email) -> Person:
    try:
        response = await client.post(
            "/person/identify", {"emails": [email.lookup]}, ctx, estimate=1.0, cache=True, note="who is this?"
        )
    except PermissionDenied:
        # Identify is enabled per account. Keep every path that doesn't need it working.
        return await _resolve_by_name_and_domain(client, ctx, email)
    except (CrustdataError, BudgetExceeded):
        return Person(status="unavailable")

    row = dig(response.data, 0, default={})
    status = row.get("match_status") if isinstance(row, dict) else None
    if status == "redacted":
        return Person(status="redacted")
    match = dig(row, "matches", 0)
    if status != "matched" or not match:
        return Person(status="not_found")
    return _person_from(match.get("person_data") or {}, confidence=match.get("confidence_score", 0), method="email")


async def _resolve_by_name_and_domain(client: CrustdataClient, ctx: RunContext, email: Email) -> Person:
    """Fallback for keys without identify. It only works where the domain says something."""
    from app.pipeline.gates import is_freemail

    name_part = email.local.replace(".", " ").replace("_", " ").replace("-", " ").split()
    if is_freemail(email.domain) or not name_part or name_part[0] in GENERIC_LOCALS:
        return Person(status="unavailable")
    body = {
        "filters": {"op": "and", "conditions": [
            {"field": "experience.employment_details.current.company_website_domain", "type": "=", "value": email.domain},
            {"field": "basic_profile.name", "type": "(.)", "value": " ".join(name_part)},
        ]},
        "fields": ["crustdata_person_id", "basic_profile", "social_handles", "metadata.updated_at"],
        "limit": 3,
    }
    try:
        response = await client.post("/person/search", body, ctx, estimate=0.39, note="identify fallback: name + domain")
    except (CrustdataError, BudgetExceeded):
        return Person(status="unavailable")
    profiles = dig(response.data, "profiles", default=[])
    if len(profiles) != 1:  # Two matches means we can't tell who this is, so don't guess.
        return Person(status="unavailable")
    return _person_from(profiles[0], confidence=0.8, method="name_and_domain")


async def _identify_company(client: CrustdataClient, ctx: RunContext, body: dict[str, Any]) -> Company:
    try:
        response = await client.post("/company/identify", body, ctx, cache=True, note="which company?")
    except (CrustdataError, BudgetExceeded):
        return Company()
    match = dig(response.data, 0, "matches", 0)
    if not match:
        return Company()
    company_data = match.get("company_data") or {}
    info = company_data.get("basic_info") or {}
    return Company(
        matched=True,
        company_id=company_data.get("crustdata_company_id"),
        name=info.get("name") or "",
        domain=info.get("primary_domain") or "",
        description=info.get("description") or "",
        company_type=info.get("company_type") or "",
        industries=info.get("industries") or [],
    )


async def resolve_company(client: CrustdataClient, ctx: RunContext, domain: str) -> Company:
    company = await _identify_company(client, ctx, {"domains": [domain]})
    if company.matched and not company.domain:
        company.domain = domain
    return company


async def resolve_employer(client: CrustdataClient, ctx: RunContext, person: Person) -> Company:
    """Identify gives no employer, which leaves a matched Gmail signup with no company."""
    if not person.profile_url:
        return Company()
    try:
        response = await client.post(
            "/person/enrich",
            {"professional_network_profile_urls": [person.profile_url], "fields": ["experience"]},
            ctx,
            estimate=1.0,
            note="current employer",
        )
    except (CrustdataError, BudgetExceeded):
        return Company()
    data = dig(response.data, 0, "matches", 0, "person_data", default={})
    employer = dig(data, "experience", "employment_details", "current", "name", default="")
    if not employer:
        return Company()
    return await _identify_company(client, ctx, {"names": [employer]})


def remember_person(signup_id: str, person_id: int) -> str:
    """Stores the identity and returns the signup that first claimed it."""
    db.update_signup(signup_id, person_id=person_id)
    return db.claim_identity(f"person:{person_id}", signup_id)
