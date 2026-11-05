"""Reads the profile report the ReAct loop writes. It's the profile we work from.

The report has front matter for the fields our gates need, and sections of facts that each end in
a citation. We keep it as markdown because that's what the loop produces and it's what a person
can check. This module turns it into the `Person`, `Company` and evidence rows the pipeline runs on.

Not everything in a report belongs in front of Claude. Ruled-out namesakes are other people, and
how we proved someone's identity isn't something to quote back at them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.models import Company, Person

SCHEMA = "user-profile/v1"
RESOLVED = "resolved"
CONFIDENCE = {"confirmed": 0.95}
UNSURE = 0.6  # Under match_confidence_min, so an unknown label asks rather than guesses.

EVIDENCE_SECTIONS = (
    "Current role", "Company", "Experience", "Education", "Skills and projects", "Recent activity",
    "Conflicts and caveats",
)
CAVEATS = "Conflicts and caveats"
MAX_FACT = 240

SECTION = re.compile(r"^##\s+(.+?)\s*$")
CITATION = re.compile(r"\s\[(?=[a-z_]+(?:\s·|;|\]))(.*)\]\s*$")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w")
PHONE = re.compile(r"(?<![\d-])\+\d[\d\s().-]{7,}\d|\b\d{10}\b")


class ReportError(ValueError):
    """The report can't be trusted, so the basic builder takes over."""


class ReportMeta(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    schema_name: str = Field(alias="schema")
    status: str
    email: str
    confidence: str = ""
    resolved_name: str = ""
    crustdata_person_id: str | int | None = None
    crustdata_company_id: str | int | None = None
    linkedin_url: str = ""
    headline: str = ""
    current_title: str = ""
    current_company: str = ""
    company_domain: str = ""
    location: str = ""
    persona: str = ""
    crustdata_credits: float = 0.0
    tools_used: list[str] = []


@dataclass
class Fact:
    text: str
    source: str = "profile report"
    field: str = ""
    date: str = ""


@dataclass
class Report:
    meta: ReportMeta
    sections: dict[str, list[Fact]] = field(default_factory=dict)
    raw: str = ""

    @property
    def resolved(self) -> bool:
        return self.meta.status == RESOLVED and bool(self.meta.resolved_name)

    @property
    def confidence(self) -> float:
        return CONFIDENCE.get(self.meta.confidence, UNSURE)


def mask(text: str) -> str:
    """Email citations print the cited fact, so contact details never become evidence."""
    return PHONE.sub("[phone]", EMAIL.sub("[email]", text))


def _fact(line: str) -> Fact:
    body = line[2:].strip()
    found = CITATION.search(body)
    if not found:
        return Fact(body)
    first = [part.strip() for part in found.group(1).split(";")[0].split("·")]
    date = next((part for part in first if DATE.fullmatch(part)), "")
    return Fact(body[:found.start()].strip(), first[0], first[1] if len(first) > 1 else "", date)


def _sections(body: str) -> dict[str, list[Fact]]:
    sections: dict[str, list[Fact]] = {}
    current = ""
    for line in body.splitlines():
        heading = SECTION.match(line)
        if heading:
            current = heading.group(1)
            sections.setdefault(current, [])
        elif current and line.startswith("- "):
            sections[current].append(_fact(line))
    return sections


def parse(text: str, email: str) -> Report:
    """Raises ReportError for anything we can't trust, including a report about someone else."""
    parts = (text or "").split("---\n", 2)
    if len(parts) != 3 or parts[0].strip():
        raise ReportError("no front matter")
    try:
        data: Any = yaml.safe_load(parts[1])
        meta = ReportMeta.model_validate(data)
    except (yaml.YAMLError, ValidationError) as exc:
        raise ReportError(f"bad front matter: {type(exc).__name__}") from exc
    if meta.schema_name != SCHEMA:
        raise ReportError(f"unknown schema {meta.schema_name}")
    if meta.email.strip().lower() != email.strip().lower():
        raise ReportError("the report is about a different email")
    return Report(meta, _sections(parts[2]), text)


def _is_personal_trail(fact: Fact) -> bool:
    """Commit history tied to an address proves identity. It isn't something to say to someone."""
    return fact.source == "email_lookup" or "github" in f"{fact.field} {fact.text}".lower()


def evidence_rows(report: Report) -> list[dict[str, str]]:
    rows = []
    for section in EVIDENCE_SECTIONS:
        for fact in report.sections.get(section, []):
            if _is_personal_trail(fact):
                continue
            text = mask(fact.text)[:MAX_FACT]
            value = f"Caveat: {text}" if section == CAVEATS else text
            rows.append({"source": fact.source, "field": fact.field or section, "value": value, "date": fact.date})
    return rows


def apply(report: Report, person: Person, company: Company) -> tuple[Person, Company]:
    """The report wins when it resolved someone. If it didn't, what the pre-check found stands."""
    if not report.resolved:
        return person, company
    meta = report.meta
    places = [part.strip() for part in meta.location.split(",") if part.strip()]
    person_id = str(meta.crustdata_person_id or "")
    resolved = Person(
        status="matched",
        confidence=report.confidence,
        person_id=int(person_id) if person_id.isdigit() else None,
        name=meta.resolved_name,
        headline=meta.headline,
        title=meta.current_title,
        city=places[0] if places else "",
        country=places[-1] if len(places) > 1 else "",
        profile_url=meta.linkedin_url,
        match_method="report",
        match_note=f"identity {meta.confidence or 'unrated'} in the profile report",
        summary=mask(meta.persona)[:MAX_FACT],
        employer=meta.current_company,
        employer_domain=meta.company_domain,
        extra_evidence=evidence_rows(report),
    )
    if company.matched and company.domain == meta.company_domain:
        return resolved, company
    company_id = str(meta.crustdata_company_id or "")
    return resolved, Company(
        matched=bool(meta.company_domain),
        company_id=int(company_id) if company_id.isdigit() else None,
        name=meta.current_company,
        domain=meta.company_domain,
    )
