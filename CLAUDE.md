# CrustFlow

An agent that does a solutions engineer's job for every self-serve signup to Crustdata. From nothing but a signup email it works out who the person is, infers what they need (citing its evidence), runs their first Crustdata API query for them, and emails real results plus the exact code that produced them and a one-click sandbox for their second call. High-fit accounts go to sales with a credit-based estimate; students, competitors and abusive signups never reach a salesperson.

Built at ContextCon 04 (IIT Kanpur; Crustdata x Y Combinator), theme "Services, Replaced". The service replaced: the solutions engineer who builds a custom proof of concept for each promising account.

## Where we left off
- Building v1. `docs/spec.md` is the source of truth for the MVP; `docs/build-log.md` records problems, what worked and what didn't, as they happen. Add to it whenever something fails, surprises us or changes the design.
- Decided: team of up to 4; FastAPI with Jinja, vanilla JS, SSE and SQLite; Anthropic Python SDK with `claude-opus-5-5` (env `LLM_MODEL`); real Resend email and Slack webhook, always mirrored in the dashboard, with a recipient allowlist; sandbox runs on our key.
- First real run done on 5 Nov: both query playbooks, every gate and a sandbox pill work on real Crustdata data. Blocked on Crustdata enabling `/person/identify` on our key. Our Anthropic key needs `ANTHROPIC_WORKSPACE_ID`. Next: the gtm search loses its industry filter when Claude proposes a non-canonical market. Also needed: a Slack webhook, a host for one always-on container, and test identities. `CRUSTDATA_MODE=sim` still runs everything without keys.

## Running it
- App: `uv run uvicorn app.main:app --port 8000`. With no `.env` it runs on the simulator, so no keys are needed.
- Tests: `uv run pytest`. Test matrix against a running server: `uv run python scripts/run_matrix.py --reset`.
- Real API check, once a key exists: `uv run python scripts/probe_api.py --yes --email <work email>`.

## Hackathon constraints
- Questions for their engineers are in `docs/spec.md` under "Open questions".
- From the Builder Handbook (the PDF is gitignored):
  - **Commit history:** coding starts at 11:00 PM on 5 Nov, in a new repo whose commit history starts then. This repo's first commit is 9:59 PM, so it can't be submitted as is. Confirm the way forward with an organiser. Never backdate or rewrite history.
  - **Agents stay in the room:** during the event, agents talk only to our team and the organisers, never to real people outside. Keep `EMAIL_ALLOWLIST` explicit and never use `*`.
  - **Team:** up to 4 people.
  - **Submit by 7:00 AM:** a public repo, the README, one two-minute video link that plays in a private window, a diagram link open to anyone, and every member's details exactly as on the YC registration. Later submissions replace earlier ones.
  - **Theme:** closest is 9, Revenue: "Answer and route every inbound lead within a minute, without inventing a claim."
- Judges score as the customer who would buy the service. Design every feature against these (ties go to the first, then the second):
  1. **End-to-end execution (25):** a real request goes in and finished work comes out. It asks a person only when the answer changes the result.
  2. **Facts and verification (20):** every fact is right for the day it's used, with reasons and sources. One person or company under two names stays one record. When it can't check a fact, it says so instead of guessing.
  3. **Robustness and edge cases (20):** messy input, missing fields, tools that time out or return nonsense. After a crash or retry it continues where it stopped and never sends or pays twice.
  4. **Customer value and idea (20):** a job businesses pay for today, with an approach that isn't obvious.
  5. **Demo and understanding (15):** the approaches weighed, why this one, what worked and didn't, the hardest case, and what comes next.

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
- Rate limits (requests/min): company enrich 15; person search, identify, job search 30; web search and fetch 10; autocomplete 300 (confirmed by `/account/endpoints`). Route every call through one throttled client with exponential backoff and jitter; honour `Retry-After`.
- Cache identify and company-enrich results by domain so demo reruns cost nothing.
- Empty results cost 0 credits. One malformed email in a sync identify call rejects the whole request, so validate first.
- Verified on our key, including the 15,000-credit hackathon key: `/person/identify` is disabled (403) and missing from the handbook's API list, so don't design around it being enabled; fractional credits are not rounded up per call, and company search charges for premium groups, so request only the free fields. `GET /account/endpoints` lists every field, limit and price for free. Person-search semantic syntax is still untested and unused.
- Full notes: `docs/crustdata-api.md`. Crustdata MCP server for this project: `claude mcp add --transport http --scope project crustdata https://install.crustdata.com/mcp` (writes `.mcp.json`), then authenticate with `/mcp`.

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
