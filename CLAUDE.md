# CrustFlow

An agent that does a solutions engineer's job for every self-serve signup to Crustdata. From nothing but a signup email it works out who the person is, infers what they need (citing its evidence), runs their first Crustdata API query for them, and emails real results plus the exact code that produced them and a one-click sandbox for their second call. High-fit accounts go to sales with a credit-based estimate; students, competitors and abusive signups never reach a salesperson.

Built at ContextCon 04 (IIT Kanpur; Crustdata x Y Combinator), theme "Services, Replaced". The service replaced: the solutions engineer who builds a custom proof of concept for each promising account.

## Where we left off
- Building v1. `docs/spec.md` is the source of truth for the MVP; `docs/build-log.md` records problems, what worked and what didn't, as they happen. Add to it whenever something fails, surprises us or changes the design.
- Decided: team of 4 or more; FastAPI with Jinja, vanilla JS, SSE and SQLite; Anthropic Python SDK with `claude-opus-5-5` (env `LLM_MODEL`); real Resend email and Slack webhook, always mirrored in the dashboard, with a recipient allowlist; sandbox runs on our key.
- Still needed from the team: Crustdata, Anthropic and Resend keys, a Slack webhook, a host for one always-on container, and test identities. Until keys exist, `CRUSTDATA_MODE=sim` runs everything against an in-process simulator.

## Running it
- App: `uv run uvicorn app.main:app --port 8000`. With no `.env` it runs on the simulator, so no keys are needed.
- Tests: `uv run pytest`. Test matrix against a running server: `uv run python scripts/run_matrix.py --reset`.
- Real API check, once a key exists: `uv run python scripts/probe_api.py --yes --email <work email>`.

## Hackathon constraints
- Questions for their engineers are in `docs/spec.md` under "Open questions".
- Judges ask four questions. Design every feature against them:
  1. Does the agent take a request all the way to finished work, bringing in a person only for exceptions?
  2. Does every claim cite its source?
  3. Does it hold up against messy inputs and unexpected tool responses?
  4. Does the demo show the result clearly?

## The pipeline (MVP)
1. **Intake**: signup event `{email}` (from a signup form or a "simulate signup" button).
2. **Gates, before spending credits**: malformed email; disposable domain; `+alias` normalisation; repeat identity (same `crustdata_person_id` as an earlier signup); `crustdata.com` goes to an internal branch; competitor data vendors go to the human queue.
3. **Identify**: `POST /company/identify` on the domain (free) and `POST /person/identify` (1 credit per match; accepts personal emails). Unresolved: send a "What are you building?" email with three one-click buttons.
4. **Academic split**: `.ac.in` / `.edu` faculty and researchers get the academic playbook. Only students get the zero-credit guide and no sales alert. Never treat every `.ac.in` address as a student (some judges are IIT Kanpur professors).
5. **Context**: `POST /company/enrich` (`basic_info`, `headcount`, `funding`, `hiring`), cached by domain; `POST /job/search` for that company, limit 5 (titles, `job_details.source`).
6. **Playbook**: LLM structured output picks one of a fixed list: `recruiting`, `gtm`, `academic`, `student`, `unknown` (`investor` is a stretch goal). The model never writes free-form API queries.
7. **Query**: playbook template plus LLM-proposed values, each snapped to a canonical value with autocomplete (free), then `POST /person/search` (or company search), limit 10, minimal `fields`. If fewer than 10 results, relax the strictest filter and retry. Never send an empty result.
8. **Deliver**: email with cited reasons, a "wrong guess?" link, 10 results (name, title, company, profile link only) and copy-paste curl and Python using the exact filters; plus `/sandbox/{id}` with 2-3 filter pills that fire the second call.
9. **Route**: high fit gets a Slack card (who, why with citations, estimated credits per month, freshest signal in the results). Low fit: no sales alert.
10. **Dashboard**: live log of every Crustdata call (endpoint, latency, `X-Credits-Used`), email preview, sandbox, Slack card, and each signup's status.

"Activated" means the signup made a successful second call (a sandbox pill). Sales briefs are counted separately.

## Crustdata rules
- Base URL `https://api.crustdata.com`. Every request: `Authorization: Bearer $CRUSTDATA_API_KEY`, `x-api-version: 2025-11-01`, `content-type: application/json`.
- Indexed endpoints only. Never call the professional-network live endpoints (`/person|company|job/professional_network/.../live`) or `enrich_realtime`: enterprise-only and slow. Web search and fetch (`/web/search/live`, `/web/enrich/live`) are fine.
- Always pass `fields`; without it enrich returns basic info only. In person search, `experience`, `education` and `skills` each add 0.1 credits per result to filter on and 0.1 to receive (on top of 0.03), so request the minimum.
- Log `X-Credits-Used` from every response. Per-signup credit caps: student 1, unknown 1, standard 8. Stop and fall back when a cap would be exceeded.
- Rate limits (requests/min): company enrich 15; person search, identify, job search 30; web search and fetch 10; autocomplete 300 or 45 (the docs conflict, so throttle at 45 until confirmed). Route every call through one throttled client with exponential backoff and jitter; honour `Retry-After`.
- Cache identify and company-enrich results by domain so demo reruns cost nothing.
- Empty results cost 0 credits. One malformed email in a sync identify call rejects the whole request, so validate first.
- Not yet verified; test before relying on it: person-search semantic syntax (a `search` block ranks by meaning; `"mode": "hybrid"` is not documented), how fractional credits round per call (the docs say balance deduction rounds up), and whether our key has `/person/identify` enabled. `scripts/probe_api.py` checks these once a key exists.
- Full notes: `docs/crustdata-api.md`. Crustdata MCP server for this project: `claude mcp add --transport http --scope project crustdata https://mcp.crustdata.com/mcp` (writes `.mcp.json`), then authenticate with `/mcp`.

## Output rules
- Every inference shown to a signup or to sales cites its evidence: record, field and date (e.g. "3 open recruiter roles, job/search, posted Oct 2026").
- Lead with value. Never recite the signup's profile back to them.
- Result emails contain names, titles, companies and profile links only, never anyone's contact details.
- Below a confidence threshold, ask (three buttons) instead of guessing.
- Every external failure (Crustdata 4xx/5xx/429, LLM error, email failure) shows in the dashboard log and degrades to a safe path. Nothing crashes mid-demo.

## Test matrix (signups the agent has never seen)
Teammate work email (high fit); the same teammate's second email (repeat-identity catch); student Gmail; `iitk.ac.in` faculty; `crustdata.com`; disposable domain; malformed email; unknown or brand-new domain.

## Conventions
- Secrets in `.env` (template: `.env.example`). Never commit keys.
- Fixed playbooks and templates beat free-form generation.
- Keep a deterministic replay of one full run (cached responses) for the demo video in case the venue Wi-Fi fails.
- Last hour: README with architecture, setup and demo link. Record the video by about 6:15 AM.

## Docs
- `docs/spec.md`: corrected MVP spec, acceptance criteria, cut list, open questions. Start here.
- `docs/crustdata-api.md`: endpoints, costs, limits, fields, gotchas, and our verified findings.
- `docs/build-log.md`: problems faced, what didn't work, what worked, and better alternatives.
- `docs/research.md`: evidence for the problem, competitor landscape, sources.
- Private and gitignored: `CLAUDE.local.md` (strategy, judges, pitch) and `notes/` (idea history, original PRD and its review, prep checklist).
