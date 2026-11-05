"""Pieces shared by every playbook. Templates here are fixed; only their values vary."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any

from app.pipeline.identify import dig

TITLE = "experience.employment_details.current.title"
SENIORITY = "experience.employment_details.current.seniority_level"
DOMAIN = "experience.employment_details.current.company_website_domain"
COUNTRY = "basic_profile.location.country"
LOCATION = "basic_profile.location.full_location"

PERSON_FIELDS = [
    "crustdata_person_id",
    "basic_profile.name",
    "experience.employment_details.current.title",
    "experience.employment_details.current.name",
    "experience.employment_details.current.start_date",
    "social_handles.professional_network_identifier.profile_url",
    "updated_at",
]
COMPANY_FIELDS = [
    "crustdata_company_id",
    "basic_info.name",
    "basic_info.primary_domain",
    "basic_info.industries",
    "headcount.total",
    "headcount.growth_percent",
    "locations.country",
]

# Nice to have, used only for the sales freshness signal. If a key refuses them, search without them.
OPTIONAL_FIELDS = {"updated_at", "experience.employment_details.current.start_date"}

PREMIUM_GROUPS = ("experience", "education", "skills")


@dataclass
class Rung:
    """One step on a relax ladder: the query, and what we gave up to get to it."""

    label: str
    body: dict[str, Any]


@dataclass
class PillDef:
    id: str
    label: str
    hint: str
    endpoint: str
    body: dict[str, Any]
    kind: str = "people"


def cond(field: str, kind: str, value: Any) -> dict[str, Any]:
    return {"field": field, "type": kind, "value": value}


def person_body(conditions: list[dict[str, Any]], limit: int = 10) -> dict[str, Any]:
    filters = conditions[0] if len(conditions) == 1 else {"op": "and", "conditions": conditions}
    return {"filters": filters, "fields": list(PERSON_FIELDS), "limit": limit}


def conditions_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    filters = body.get("filters") or {}
    return list(filters["conditions"]) if "conditions" in filters else ([filters] if filters else [])


def with_conditions(body: dict[str, Any], conditions: list[dict[str, Any]]) -> dict[str, Any]:
    updated = copy.deepcopy(body)
    updated["filters"] = conditions[0] if len(conditions) == 1 else {"op": "and", "conditions": conditions}
    return updated


def add_condition(body: dict[str, Any], condition: dict[str, Any]) -> dict[str, Any]:
    return with_conditions(body, [*conditions_of(body), condition])


def replace_condition(
    body: dict[str, Any], field: str, build: Callable[[dict[str, Any]], dict[str, Any] | None]
) -> dict[str, Any]:
    """Rewrites or drops one filter. Pills use this so that each changes exactly one thing."""
    updated = []
    for condition in conditions_of(body):
        if condition["field"] != field:
            updated.append(condition)
            continue
        replacement = build(condition)
        if replacement is not None:
            updated.append(replacement)
    return with_conditions(body, updated)


def has_filter(body: dict[str, Any], field: str) -> bool:
    return any(c["field"] == field for c in conditions_of(body))


def _groups(paths: list[str]) -> int:
    return len({p.split(".")[0] for p in paths} & set(PREMIUM_GROUPS))


def person_cost_per_result(body: dict[str, Any]) -> float:
    """0.03 base, plus 0.1 per premium group filtered on and 0.1 per premium group received."""
    filter_paths = [c["field"] for c in conditions_of(body)]
    return round(0.03 + 0.1 * _groups(filter_paths) + 0.1 * _groups(body.get("fields", [])), 4)


def person_rows(data: Any) -> list[dict[str, Any]]:
    rows = []
    for profile in dig(data, "profiles", default=[]) or []:
        if not isinstance(profile, dict):
            continue
        current = dig(profile, "experience", "employment_details", "current", default={})
        rows.append({
            "name": dig(profile, "basic_profile", "name", default=""),
            "title": dig(current, "title", default=""),
            "company": dig(current, "name", default=""),
            "url": dig(profile, "social_handles", "professional_network_identifier", "profile_url", default=""),
            # Kept for the sales freshness signal. Never rendered in the signup's email.
            "start_date": str(dig(current, "start_date", default="")),
            "updated_at": str(profile.get("updated_at") or ""),
        })
    return [r for r in rows if r["name"]]


def company_rows(data: Any) -> list[dict[str, Any]]:
    rows = []
    for company in dig(data, "companies", default=[]) or []:
        if not isinstance(company, dict):
            continue
        rows.append({
            "name": dig(company, "basic_info", "name", default=""),
            "domain": dig(company, "basic_info", "primary_domain", default=""),
            "industry": ", ".join(dig(company, "basic_info", "industries", default=[]) or []),
            "headcount": dig(company, "headcount", "total"),
            "growth": dig(company, "headcount", "growth_percent", "6m"),
        })
    return [r for r in rows if r["name"]]
