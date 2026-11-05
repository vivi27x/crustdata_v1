"""The agent, start to finish. Whatever goes wrong, a signup ends in a safe, visible state."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import importlib
import logging
import secrets
import time
from typing import Any

from app import db, events
from app.crustdata.client import BudgetExceeded, CrustdataError, Ledger, RunContext
from app.models import (
    Company,
    Decision,
    Evidence,
    Person,
    Playbook,
    QueryOutcome,
    Reason,
    Status,
    dig,
)
from app.pipeline import classify as classify_module
from app.personas import Segment, VendorPersona
from app.pipeline import deliver, gates, profiles, query, route
from app.pipeline.classify import default_slots, is_researcher, is_student
from app.pipeline.context import add_context, build_evidence
from app.playbooks.defaults import FALLBACK_COUNTRY
from app.services import Services

log = logging.getLogger("crustflow")

MAX_INTENT_RUNS = 2
FALLBACK_INDUSTRY = "Software Development"


def persona_of(s: Services, signup: dict[str, Any]) -> VendorPersona:
    return s.personas.get(signup.get("persona_id") or "") or s.personas[s.settings.vendor_persona]


async def _build(s: Services, ctx: RunContext, step: str, *args: Any) -> Any:
    """Runs one profile step. The ReAct loop gets first go, and any failure uses the basic builder."""
    if s.settings.profile_builder == "react":
        try:
            builder = importlib.import_module("app.pipeline.react_profiles")
            async with asyncio.timeout(s.settings.profile_timeout_s):
                return await getattr(builder, step)(s.client, ctx, *args)
        except Exception as exc:  # noqa: BLE001 - a loop failure must not cost the signup their email.
            why = f"ReAct {step} failed ({type(exc).__name__}), so the basic builder took over"
            events.publish("call", db.log_call(signup_id=ctx.signup_id, kind="agent", endpoint="profile", note=why))
    return await getattr(profiles, step)(s.client, ctx, *args)


def summary(signup: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": signup["id"],
        "email": signup["email_raw"],
        "status": signup["status"],
        "playbook": signup.get("playbook"),
        "route": signup.get("route", ""),
        "credits": round(db.credits_for(signup["id"]), 2),
        "sandbox_credits": round(db.credits_for(signup["id"], kind="sandbox"), 2),
        "ttfr_ms": signup.get("ttfr_ms"),
        "created_at": signup["created_at"],
    }


def set_state(signup_id: str, status: Status | None = None, **fields: Any) -> None:
    if status is not None:
        fields["status"] = status.value
    db.update_signup(signup_id, **fields)
    signup = db.get_signup(signup_id)
    if signup:
        events.publish("signup", summary(signup))


def delivery_note(signup_id: str, channel: str, status: str, detail: str) -> None:
    events.publish(
        "call",
        db.log_call(
            signup_id=signup_id, kind="delivery", endpoint=channel,
            status=200 if status == "sent" else (500 if status == "failed" else None),
            note=f"{status}: {detail}" if detail else status,
        ),
    )


async def send_email(s: Services, signup_id: str, to: str, subject: str, html: str) -> str:
    result = await s.mailer.send(to, subject, html)
    delivery_note(signup_id, "email", result.status, result.detail)
    db.update_signup(
        signup_id, email_subject=subject, email_html=html, email_to=to,
        email_status=result.status, email_detail=result.detail,
    )
    return result.status


def intent_token_for(signup_id: str) -> str:
    signup = db.get_signup(signup_id) or {}
    token = signup.get("intent_token") or secrets.token_urlsafe(16)
    db.update_signup(signup_id, intent_token=token)
    return token


async def ask_intent(s: Services, signup_id: str, to: str, why: str, *, status: Status = Status.AWAITING_INTENT) -> None:
    """Below the confidence bar we ask. Buttons cost nothing and never send an empty result."""
    persona = persona_of(s, db.get_signup(signup_id) or {})
    subject, html = deliver.render_intent(s.settings, intent_token_for(signup_id), persona)
    await send_email(s, signup_id, to, subject, html)
    set_state(signup_id, status, playbook=Playbook.UNKNOWN.value, route=why)


async def nurture_student(s: Services, signup_id: str, to: str) -> None:
    subject, html = deliver.render_student(s.settings, intent_token_for(signup_id))
    await send_email(s, signup_id, to, subject, html)
    set_state(
        signup_id, Status.NURTURE, playbook=Playbook.STUDENT.value,
        route="Self-serve nurture, 0 rep hours", sales_alert="suppressed",
    )


def to_human(signup_id: str, reason: str, detail: str) -> None:
    db.add_human_item(signup_id, reason, detail)
    events.publish("human", {"signup_id": signup_id, "reason": reason, "detail": detail})
    set_state(signup_id, Status.HUMAN_QUEUE, route=reason, route_detail=detail, sales_alert="suppressed")


async def finish_gate(s: Services, signup_id: str, email: gates.Email, gate: gates.GateResult) -> None:
    if gate.human:
        to_human(signup_id, gate.reason, gate.detail)
        return
    subject, html = deliver.render_internal()
    await send_email(s, signup_id, email.lookup, subject, html)
    set_state(signup_id, gate.status, route=gate.reason, route_detail=gate.detail, sales_alert="suppressed")


async def query_and_deliver(
    s: Services, ctx: RunContext, signup_id: str, to: str, person: Person, company: Company, decision: Decision
) -> None:
    persona = persona_of(s, db.get_signup(signup_id) or {})
    if decision.playbook is Playbook.MESSAGE:
        await deliver_message(s, signup_id, to, person, company, decision, persona)
        return

    set_state(signup_id, Status.QUERYING, playbook=decision.playbook.value)
    outcome = await query.run_query(s.client, ctx, decision, company.domain)
    store_query(signup_id, outcome)
    if outcome.empty:
        await ask_intent(s, signup_id, to, "No results after relaxing, so we asked what they're building")
        return

    set_state(signup_id, Status.DELIVERING)
    sandbox_token = secrets.token_urlsafe(16)
    subject, html = deliver.render_results(s.settings, decision, outcome, sandbox_token, intent_token_for(signup_id))
    signup = db.get_signup(signup_id) or {}
    ttfr_ms = int((time.time() - signup.get("created_at", time.time())) * 1000)
    kind = deliver.row_kind(decision)
    db.update_signup(
        signup_id,
        sandbox_token=sandbox_token,
        pills=query.pills_for(decision, outcome),
        request={"endpoint": outcome.primary.endpoint, "body": outcome.primary.body} if outcome.primary else None,
        result_kind=kind,
        result_columns=list(deliver.COLUMNS[kind]),
        result_rows=deliver.table_rows(kind, outcome.rows),
        ttfr_ms=ttfr_ms,
    )
    await send_email(s, signup_id, to, subject, html)
    await route_signup(s, signup_id, to, person, company, decision, outcome, persona)


async def deliver_message(
    s: Services, signup_id: str, to: str, person: Person, company: Company, decision: Decision, persona: VendorPersona
) -> None:
    """For a vendor with no search to run: the tailored message is the first result."""
    set_state(signup_id, Status.DELIVERING, playbook=decision.playbook.value)
    subject, html = deliver.render_message(s.settings, decision, persona, intent_token_for(signup_id))
    signup = db.get_signup(signup_id) or {}
    db.update_signup(signup_id, ttfr_ms=int((time.time() - signup.get("created_at", time.time())) * 1000))
    await send_email(s, signup_id, to, subject, html)
    await route_signup(s, signup_id, to, person, company, decision, QueryOutcome(decision.playbook, None, []), persona)


async def route_signup(
    s: Services, signup_id: str, to: str, person: Person, company: Company, decision: Decision,
    outcome: QueryOutcome, persona: VendorPersona,
) -> None:
    if route.is_high_fit(s.settings, decision, company, persona):
        brief = route.build_brief(person, company, decision, outcome, to)
        slack_status, detail = await s.slack.post(brief)
        delivery_note(signup_id, "slack", slack_status, detail)
        set_state(
            signup_id, Status.DELIVERED, brief=brief, slack_status=slack_status, slack_detail=detail,
            route="High fit: sales brief", sales_alert="sent",
        )
    else:
        set_state(signup_id, Status.DELIVERED, route="Self-serve nurture, 0 rep hours", sales_alert="suppressed")


def store_identity(signup_id: str, person: Person, company: Company) -> None:
    db.update_signup(signup_id, person=dataclasses.asdict(person), company=dataclasses.asdict(company))


def store_decision(signup_id: str, decision: Decision, evidence: list[Evidence]) -> None:
    db.update_signup(
        signup_id,
        decision={
            "playbook": decision.playbook.value,
            "confidence": decision.confidence,
            "decided_by": decision.decided_by,
            "segment": decision.segment,
            "reasons": [r.to_dict() for r in decision.reasons],
            "opening": decision.opening.to_dict() if decision.opening else None,
            "slots": decision.slots.model_dump(),
        },
        evidence=[dataclasses.asdict(e) for e in evidence],
    )


def store_query(signup_id: str, outcome: QueryOutcome) -> None:
    db.update_signup(
        signup_id,
        attempts=[dataclasses.asdict(a) for a in outcome.attempts],
        snaps=outcome.snaps,
        relaxed=outcome.relaxed,
        companies=outcome.supporting_rows,
    )


async def run_signup(s: Services, signup_id: str) -> None:
    settings = s.settings
    signup = db.get_signup(signup_id)
    if signup is None:
        return
    set_state(signup_id, Status.GATING)

    email = gates.normalise(signup["email_raw"])
    if email is None:
        set_state(
            signup_id, Status.REJECTED, route="That doesn't look like an email address",
            route_detail="Rejected before any call. The signup form asks them to retype it.",
            sales_alert="suppressed",
        )
        return
    set_state(signup_id, email_norm=email.dedupe_key, domain=email.domain, lookup_email=email.lookup)

    persona = persona_of(s, signup)
    gate = gates.free_gates(email, signup_id, persona)
    if gate is not None:
        await finish_gate(s, signup_id, email, gate)
        return

    ctx = RunContext(signup_id, Ledger(cap=settings.budget_initial))
    set_state(signup_id, Status.IDENTIFYING)
    person, company = await _build(s, ctx, "find", email, signup.get("name", ""), persona)
    store_identity(signup_id, person, company)

    # Gates that need to know who this is, before anything expensive.
    if person.person_id is not None:
        holder = profiles.remember_person(signup_id, person.person_id, persona)
        if holder != signup_id:
            first = db.get_signup(holder) or {}
            to_human(
                signup_id,
                "Repeat identity",
                f"Same crustdata_person_id ({person.person_id}) as {first.get('email_raw', 'an earlier signup')}. "
                "Possible free-credit farming, so no new proof of concept.",
            )
            return

    if person.matched and persona.has("student") and is_student(person):
        await nurture_student(s, signup_id, email.lookup)
        return

    academic_domain = gates.is_academic(email.domain)
    if person.matched and person.confidence < settings.match_confidence_min:
        await ask_intent(s, signup_id, email.lookup, f"Identity match too weak ({person.confidence:.2f}), so we asked")
        return
    if not person.matched and (not company.matched or academic_domain):
        await ask_intent(s, signup_id, email.lookup, "Couldn't identify them, so we asked what they're building")
        return

    ctx.ledger.raise_cap(settings.budget_standard)
    is_faculty = persona.has("academic") and academic_domain and person.matched and is_researcher(person)
    forced = Playbook.ACADEMIC if is_faculty else None
    if forced is None:
        set_state(signup_id, Status.RESEARCHING)
        await _build(s, ctx, "deepen", person, company, persona)
        store_identity(signup_id, person, company)
        if person.status == "redacted":
            set_state(
                signup_id, Status.WITHDRAWN, route="Data removal on file, so we stopped",
                route_detail="This person asked for their data to be removed. Nothing further was processed.",
                sales_alert="suppressed",
            )
            return

    set_state(signup_id, Status.CLASSIFYING)
    table = build_evidence(person, company)
    decision = await classify_module.classify(
        s.llm, settings, signup_id, person, company, table, email.domain, persona, forced=forced
    )
    store_decision(signup_id, decision, table.items)

    if decision.playbook is Playbook.STUDENT:
        await nurture_student(s, signup_id, email.lookup)
        return
    if (
        decision.playbook is Playbook.UNKNOWN
        or decision.confidence < settings.classify_confidence_min
        or not decision.reasons
    ):
        await ask_intent(s, signup_id, email.lookup, "Not confident enough to guess, so we asked")
        return

    await query_and_deliver(s, ctx, signup_id, email.lookup, person, company, decision)


async def safe_exit(s: Services, signup_id: str, why: str) -> None:
    """The last line of defence. If even the fallback email fails, the status still tells the truth."""
    events.publish("call", db.log_call(signup_id=signup_id, kind="agent", endpoint="safe exit", note=why))
    signup = db.get_signup(signup_id) or {}
    to = signup.get("lookup_email")
    try:
        if to and not signup.get("email_html"):
            await ask_intent(s, signup_id, to, f"{why}. Fell back to asking", status=Status.FAILED_SAFE)
        else:
            set_state(signup_id, Status.FAILED_SAFE, route=why)
    except Exception:  # noqa: BLE001 - nothing may escape the last line of defence.
        log.exception("safe exit failed for %s", signup_id)
        set_state(signup_id, Status.FAILED_SAFE, route=why)


async def _guarded(s: Services, signup_id: str, work: Any) -> None:
    try:
        async with asyncio.timeout(s.settings.pipeline_timeout_s):
            await work
    except TimeoutError:
        await safe_exit(s, signup_id, f"Timed out after {s.settings.pipeline_timeout_s:.0f} s")
    except Exception as exc:  # noqa: BLE001 - a demo must never crash on one bad signup.
        log.exception("pipeline failed for %s", signup_id)
        await safe_exit(s, signup_id, f"Unexpected {type(exc).__name__}")


async def process_signup(s: Services, signup_id: str) -> None:
    await _guarded(s, signup_id, run_signup(s, signup_id))


# ---- The second chance: an intent button or a "wrong guess?" click ----


def intent_decision(signup: dict[str, Any], segment: Segment) -> tuple[Decision, Person, Company]:
    person = Person(**signup["person"]) if signup.get("person") else Person()
    company = Company(**signup["company"]) if signup.get("company") else Company()
    slots = default_slots(person, company)
    slots.target_country = slots.target_country or FALLBACK_COUNTRY
    slots.icp_industry = slots.icp_industry or FALLBACK_INDUSTRY
    today = dt.date.today().isoformat()
    label = segment.label
    reason = Reason(f"You told us you're working on {label}.", [Evidence("E0", "signup", "intent button", label, today)])
    return Decision(segment.playbook, 1.0, [reason], slots, "intent", segment=segment.id), person, company


async def run_intent(s: Services, signup_id: str, choice: str) -> None:
    signup = db.get_signup(signup_id)
    segment = persona_of(s, signup).segment(choice) if signup else None
    if signup is None or segment is None:
        return
    to = signup.get("lookup_email")
    if not to:
        return
    runs = int(signup.get("intent_runs", 0))
    if runs >= MAX_INTENT_RUNS:
        return
    db.update_signup(signup_id, intent_runs=runs + 1, intent_choice=choice)
    if segment.playbook is Playbook.STUDENT:  # They told us, so no credits and no sales alert.
        await nurture_student(s, signup_id, to)
        return
    decision, person, company = intent_decision(signup, segment)
    store_decision(signup_id, decision, [e for r in decision.reasons for e in r.evidence])
    ledger = Ledger(cap=s.settings.budget_standard, spent=db.credits_for(signup_id))
    await query_and_deliver(s, RunContext(signup_id, ledger), signup_id, to, person, company, decision)


async def process_intent(s: Services, signup_id: str, choice: str) -> None:
    await _guarded(s, signup_id, run_intent(s, signup_id, choice))


# ---- The sandbox pill: the signup's second call ----


async def run_pill(s: Services, signup: dict[str, Any], pill: dict[str, Any]) -> dict[str, Any]:
    token = signup["sandbox_token"]
    lock = s.pill_locks.setdefault(token, asyncio.Lock())
    async with lock:  # A double click must not bill twice.
        cached = db.get_pill_run(token, pill["id"])
        if cached:
            return {**cached, "cached": True, "credits": 0}
        if db.count_pill_runs(token) >= s.settings.sandbox_pill_limit:
            return {"ok": False, "message": "That's all the free runs here. Paste the code below to keep going."}

        cost = query.pill_cost(pill)
        ctx = RunContext(signup["id"], Ledger(cap=cost), kind="sandbox")
        started = time.perf_counter()
        try:
            response = await s.client.post(pill["endpoint"], pill["body"], ctx, estimate=cost, note=f"pill: {pill['label']}")
        except BudgetExceeded:
            return {"ok": False, "message": "We've paused live runs for now. Your code below still works."}
        except CrustdataError as exc:
            return {"ok": False, "message": f"That search failed ({exc.error_type}). Nothing was charged. Try another."}

        kind = pill.get("kind", "people")
        rows = query.rows_for_kind(kind, response.data)
        result = {
            "ok": True,
            "pill": pill["id"],
            "label": pill["label"],
            "kind": kind,
            "columns": list(deliver.COLUMNS[kind]),
            "rows": deliver.table_rows(kind, rows),
            "count": len(rows),
            "total": dig(response.data, "total_count"),
            "credits": response.credits,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "request": {"endpoint": pill["endpoint"], "body": pill["body"]},
        }
        db.save_pill_run(token, pill["id"], result)
        if not signup.get("activated_at"):
            set_state(
                signup["id"], Status.ACTIVATED, activated_at=time.time(),
                activated_pill=pill["label"],
            )
        return result

