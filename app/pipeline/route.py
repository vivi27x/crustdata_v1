"""Decides who sales should see, and writes them a brief that can be checked."""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.delivery.estimate import estimate_credits
from app.models import Company, Decision, Person, Playbook, QueryOutcome


def is_high_fit(settings: Settings, decision: Decision, company: Company) -> bool:
    if decision.playbook not in (Playbook.RECRUITING, Playbook.GTM) or not company.matched:
        return False
    return (company.headcount or 0) >= settings.high_fit_min_headcount or (
        company.openings or 0
    ) >= settings.high_fit_min_openings


def freshest_signal(rows: list[dict[str, Any]]) -> str:
    """The newest date in the results, as proof to open a sales conversation with."""
    candidates: list[tuple[str, str]] = []
    for row in rows:
        name = row.get("name") or "A result"
        title = row.get("title") or "their role"
        company = row.get("company") or "their company"
        if row.get("start_date"):
            candidates.append((row["start_date"][:10], f"{name} started as {title} at {company} on {row['start_date'][:10]}"))
        if row.get("updated_at"):
            candidates.append((row["updated_at"][:10], f"{name}'s profile was updated on {row['updated_at'][:10]}"))
    if not candidates:
        return "No dated signal in these results"
    return max(candidates, key=lambda item: item[0])[1]


def build_brief(person: Person, company: Company, decision: Decision, outcome: QueryOutcome, email: str) -> dict[str, Any]:
    estimate = estimate_credits(decision.playbook, company)
    title = f", {person.title}" if person.title else ""
    who = f"{person.name or email}{title}, {company.name}"
    return {
        "who": who,
        "email": email,
        "playbook": decision.playbook.value,
        "reasons": [r.to_dict() for r in decision.reasons],
        "credits_per_month": estimate.credits_per_month,
        "assumptions": estimate.assumptions,
        "freshest": freshest_signal(outcome.rows),
    }
