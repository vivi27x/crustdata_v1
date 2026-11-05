# CrustFlow

An agent that does a solutions engineer's job for every self-serve signup to Crustdata.

From nothing but a signup email, it works out who the person is, infers what they need and cites its evidence, runs their first Crustdata query, and sends real results with the exact code that produced them and a one-click sandbox for their second call. High-fit accounts go to sales with a credit estimate. Students, competitors and abusive signups never reach a salesperson.

Built at ContextCon 04 (Crustdata x Y Combinator), theme "Services, Replaced". The service replaced is the solutions engineer who builds a custom proof of concept for each promising account.

**Demo video:** to be added.

## Run it in one minute

No keys needed. Simulator mode runs the whole product against an invented population of 1,400 people.

```bash
uv sync
uv run uvicorn app.main:app --port 8000
```

Open http://localhost:8000 and press **Run 3 signups**, or type an address from the table below.

| Try this | What happens |
|---|---|
| `priya@hirefast.in` | High fit: 10 people, code, sandbox and a sales brief |
| `priya.sharma.dev@gmail.com` (after the one above) | Same person, second email: held for a human |
| `alex@northwindai.io` | Founder: companies that fit, then buyers there |
| `meera.ops@gmail.com` | Gmail: finds the employer, then serves them |
| `rohan.codes@gmail.com` | Student: free-endpoint guide, no sales alert |
| `prof.rao@iitk.ac.in` | Faculty: papers in their field, never treated as a student |
| `founder@brand-new-startup.xyz` | Unknown: asks "What are you building?" with three buttons |
| `jane@crustdata.com`, `sam@zoominfo.com`, `x@mailinator.com`, `not-an-email` | Internal, competitor, disposable and malformed gates |

**Failure drills** in the top right force a 429, a 500, a disabled endpoint, a Claude outage or a failed send, so you can watch each one recover in the call log.

## How it works

```
Signup email
  │
  ├─ Free gates        malformed, alias, repeat inbox, disposable, internal, competitor
  ├─ Identify          person (1 credit) and company (free), in parallel
  ├─ Paid gates        data-removal request, repeat identity, student split
  ├─ Context           company enrich (cached), newest 5 job posts
  ├─ Decide            Claude picks from a fixed list and cites evidence IDs; rules are the fallback
  ├─ Query             snap values with autocomplete, search, relax if under 10
  ├─ Deliver           email, curl and Python, sandbox link
  └─ Route             high fit gets a Slack card; everyone else costs 0 rep hours
```

### Four tests we designed against

| Question | How |
|---|---|
| Does it finish the job, with a person only for exceptions? | Every signup ends in a terminal state with no human step. People see only the human queue: repeats, disposable domains and competitors |
| Does every claim cite its source? | The model can only cite IDs from an evidence table built from real responses. Citations are rendered from that table, so the model can't write one. Reasons citing an unknown ID are dropped |
| Does it hold up against messy inputs and unexpected responses? | One client handles retries, backoff and budgets. Every failure ends in a safe path and shows in the log. 18 signups and the failure drills are checked by `scripts/run_matrix.py` and the test suite |
| Does the demo show the result clearly? | Live call log with latency and credits, email preview, sandbox, sales card and KPIs, all on one page |

### Design choices

- **The model never writes a query.** It returns an enum, a confidence and short strings. Playbooks are fixed templates, and every value is snapped to a canonical one, which also means an injected instruction in someone's headline can't change a query.
- **Spend is capped before each call.** Budgets start at 1 credit and rise to 8 only once someone is worth serving. If a retry would pass the cap, the limit shrinks to fit. There's also a global kill switch.
- **The emailed code reproduces the emailed rows.** Results are never merged across retries.
- **One long-running process, one worker.** The rate limiter and live event stream live in memory.

The simulator (`app/crustdata/simulator.py`) evaluates real filters, charges documented credits and rejects what the docs say the API rejects. It plugs in below the HTTP client, so sim, live and replay all run the same code.

See [docs/spec.md](docs/spec.md) for the spec, [docs/crustdata-api.md](docs/crustdata-api.md) for API notes, and [docs/build-log.md](docs/build-log.md) for what went wrong and what we learned.

## Going live

```bash
cp .env.example .env    # Then fill it in
uv run python scripts/probe_api.py --yes --email you@yourcompany.com
```

The probe checks our assumptions against the real API and prints the table for `docs/crustdata-api.md`. It spends about 5 credits. `/person/identify` is enabled per account, so ask Crustdata to turn it on: without it, personal emails can't be identified and those signups get the three buttons.

| Setting | Purpose |
|---|---|
| `CRUSTDATA_MODE` | `sim`, `live`, `record` or `replay` |
| `CRUSTDATA_API_KEY` | Your Crustdata key |
| `ANTHROPIC_API_KEY`, `LLM_MODEL` | Claude. Without a key, the rules classifier runs |
| `ANTHROPIC_WORKSPACE_ID` | Only for a key that isn't scoped to a workspace |
| `EMAIL_LIVE`, `EMAIL_API_KEY`, `EMAIL_FROM`, `EMAIL_ALLOWLIST` | Resend. Real sends go only to allowlisted addresses |
| `SLACK_LIVE`, `SLACK_WEBHOOK_URL` | Sales cards |
| `APP_BASE_URL` | The public URL used in sandbox links |
| `DEMO_PASSWORD` | Basic auth for the dashboard (user `demo`). Set this on any public host, because signups spend credits |
| `DEMO_SIGNUPS`, `MATRIX_SIGNUPS` | Comma-separated emails for the dashboard's demo buttons |

Nothing leaves the app until `EMAIL_LIVE` or `SLACK_LIVE` is on, and simulated data never does.

### Deploy

Run one always-on container with a volume at `/data`:

```bash
docker build -t crustflow .
docker run -p 8000:8000 --env-file .env -v crustflow:/data crustflow
```

Avoid serverless hosts, because the limiter and event stream need a long-lived process.

### Record a replay

For a demo that survives bad Wi-Fi:

1. Run the demo once with `CRUSTDATA_MODE=record`, including the pill clicks.
2. Restart with `CRUSTDATA_MODE=replay`. Everything then comes from `cache/replay/`, with no network, and the dashboard shows a banner.

Recordings hold real profile data and are gitignored.

## Tests

```bash
uv run pytest
uv run python scripts/run_matrix.py --reset    # Against a running server
```
