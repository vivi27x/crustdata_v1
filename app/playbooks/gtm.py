"""First query for someone selling: companies that fit, then the buyers inside them."""

from __future__ import annotations

from typing import Any

from app.playbooks.base import (
    COMPANY_FIELDS, DOMAIN, SENIORITY, TITLE, PillDef, Rung, add_condition, cond, conditions_of, person_body,
    replace_condition,
)

BUYERS = ["CXO", "Vice President", "Director"]
BUYERS_WIDE = [*BUYERS, "Owner / Partner", "Experienced Manager"]


def _company_body(conditions: list[dict[str, Any]], limit: int = 5) -> dict[str, Any]:
    filters = conditions[0] if len(conditions) == 1 else {"op": "and", "conditions": conditions}
    return {"filters": filters, "fields": list(COMPANY_FIELDS), "limit": limit}


def company_ladder(industry: str, country: str, exclude_domain: str) -> list[Rung]:
    """The last rung drops industry too. Our industry guess is the weakest input here: for many
    sellers it's their own industry, which can match nothing at all."""
    market = [cond("basic_info.industries", "in", [industry])] if industry else []
    place = [cond("locations.country", "=", country)] if country else []
    if exclude_domain:
        place.append(cond("basic_info.primary_domain", "!=", exclude_domain))
    size = [cond("headcount.total", "=>", 50), cond("headcount.total", "=<", 1000)]
    growth = [cond("headcount.growth_percent.6m", "=>", 10)]
    return [
        Rung("Growing companies, 50-1000 people", _company_body([*market, *place, *size, *growth])),
        Rung("Companies with 50-1000 people, any growth", _company_body([*market, *place, *size])),
        Rung("Companies with 50-1000 people, any industry", _company_body([*place, *size])),
    ]


def buyer_ladder(domains: list[str]) -> list[Rung]:
    at_companies = cond(DOMAIN, "in", domains)
    return [
        Rung("CXO, VP and Director buyers", person_body([at_companies, cond(SENIORITY, "in", BUYERS)])),
        Rung("Buyers including managers and owners", person_body([at_companies, cond(SENIORITY, "in", BUYERS_WIDE)])),
        Rung("Anyone at these companies", person_body([at_companies])),
    ]


def pills(body: dict[str, Any]) -> list[PillDef]:
    has_seniority = any(c["field"] == SENIORITY for c in conditions_of(body))
    result = [
        PillDef(
            "recent", "Recently changed jobs", "New leaders often buy new tools in their first 90 days.",
            "/person/search", add_condition(body, cond("recently_changed_jobs", "=", True)),
        ),
        PillDef(
            "sales_titles", "Sales leaders", "Adds a title filter for sales.",
            "/person/search", add_condition(body, cond(TITLE, "(.)", "Sales")),
        ),
    ]
    if has_seniority:
        result.append(PillDef(
            "cxo", "CXO only", "Narrows seniority to the C-suite.",
            "/person/search", replace_condition(body, SENIORITY, lambda c: {**c, "value": ["CXO"]}),
        ))
    return result
