# Build log

What went wrong while building CrustFlow, what we tried, what didn't work, what did, and which alternatives turned out better. Entries are added as things happen, newest last.

Each entry: **Problem**, **Tried**, **Worked**, and **Better alternative** where one exists.

## Planning (before any code)

### Repeat identity can't run before a paid call
- **Problem:** the spec lists repeat identity under gates that run before any paid call, but the check needs `crustdata_person_id`, which only comes from the 1-credit `/person/identify`.
- **Worked:** split the gate in two. Repeats of the same normalised email are caught free before identify. The person-ID check runs straight after identify, before anything else paid.

### Matched Gmail signups have no company
- **Problem:** `/person/identify` accepts personal emails, but its response has no employer, so the company context step had nothing to work with.
- **Tried:** the original PRD used web search to bridge from Gmail to an employer. That was already cut: it works poorly and looks invasive.
- **Worked:** `POST /person/enrich` (1 credit) for the current employer, then `/company/identify` by name (free).

### Our API notes disagreed with the live docs
- **Problem:** rereading the live docs turned up conflicts, some inside the docs themselves:
  - Autocomplete is 300/min on the rate-limits page and 45/min on the API reference.
  - Out of credits is 402 in best practices and 403 in the person-search reference.
  - `X-Credits-Used` is absent on 429 responses.
  - Growth keys are `six_months` in enrich but `6m` in company search.
  - The employer is `current.name` in `fields` but `current.company_name` in filters.
  - Job results are under `job_listings`.
  - "Founder" and "CEO" are not valid seniority values and return 400.
- **Worked:** throttle at the lower autocomplete limit, branch on `error.type` rather than status, keep seniority out of the LLM's hands. Corrections are in `docs/crustdata-api.md`.

### Credit rounding may make signups dearer than the headers suggest
- **Problem:** the credits page says balance deduction rounds a fractional cost up to the next whole credit, while `X-Credits-Used` reports the exact decimal. If that applies per call, a 5.45-credit signup really deducts about 7.
- **Status:** not tested yet. It needs a key. `scripts/probe_api.py` checks the balance before and after a fractional call.

### Model choice changed from Sonnet 5.5 to Opus 5.5
- **Problem:** we first planned `claude-sonnet-5-5` for the classifier, assuming it would be faster.
- **Worked:** the current API guidance defaults to `claude-opus-5-5`, so v1 uses it at low effort, set through `LLM_MODEL`. Latency needs measuring on the first real run; swapping back is one env var.

## Build

### No API keys at the start of the build
- **Problem:** no Crustdata, Anthropic, Resend or Slack credentials existed when building began, so nothing could call a real API.
- **Tried:** the plan was static fixtures shaped from the docs. Fixtures can only answer requests we predicted, so they can't test whether a relaxed filter really returns more people, or whether a 400 fires on a bad value.
- **Worked:** an in-process simulator (`app/crustdata/simulator.py`) that evaluates filters over an invented population of 1,400 people, computes credits from the documented pricing, and rejects what the docs say the API rejects. It plugs in as an httpx transport, so the real client code runs unchanged.
- **Better alternative:** the simulator beat fixtures. It caught bugs fixtures would have hidden, such as the empty gtm ladder below.
- **Limit:** it encodes our reading of the docs. It can't tell us the docs or our reading are wrong, so `scripts/probe_api.py` must run against the real API before the demo.

### Two signups for one person could both get through
- **Problem:** the demo lands signups at once. Two emails for one person can both finish identify before either is stored, so a "have we seen this person?" lookup passes both.
- **Worked:** an atomic claim (`INSERT OR IGNORE`, then read the holder) in `db.claim_identity`. Exactly one signup wins. A test runs both concurrently.

### A wrong-guess correction could wipe out a signup's results
- **Problem:** Priya was classified as recruiting, clicked "wrong guess" and chose Sales & GTM, and ended up with no results. Their industry was the fallback market guess, and all three gtm rungs kept that filter, so company search returned nothing.
- **Tried:** nothing else; the test failed on the first run.
- **Worked:** the last gtm rung drops the industry filter. Our industry guess is the weakest input, so it should be the first thing we give up.

### Our gate test was stricter than the feature
- **Problem:** a global kill-switch test expected 0 credits at a 0.5-credit cap and failed, because a 0.15-credit job search correctly fits under 0.5.
- **Worked:** the test now asserts total spend stays under the cap. The code was right.

### "Activated" means two different things in our docs
- **Problem:** `CLAUDE.md` says activated also covers a sales brief being sent, but the spec's acceptance criteria and KPI say a sandbox pill. If a brief set the status, it would flip before the pill click, and the demo's key moment would disappear.
- **Worked:** only a successful pill sets Activated. Briefs are counted separately on the dashboard.

### Tests wrote into the dev database
- **Problem:** the first HTTP tests failed strangely, with 16 signups where we expected 8. The app's startup connected to the real `cache/crustflow.sqlite`, the same file the running dev server was using, so tests and server shared data.
- **Worked:** the test fixture connects to its own temporary database first. `db.connect` reuses an open connection, so the app's startup picks it up.

### Headless Chrome hung on the dashboard
- **Problem:** `google-chrome --headless --virtual-time-budget` produced no screenshot of the dashboard, yet worked on `/healthz`.
- **Cause:** virtual time waits for the page to go idle, and the dashboard's open SSE connection never does.
- **Worked:** Playwright driving the system Chrome (`channel="chrome"`). No browser download, and real clicks.
- **Better alternative:** Playwright beat screenshots. It proved what API tests couldn't: updates arrive with no reload, and a pill inside the embedded sandbox flips the status live. It also caught the favicon 404 as a console error.

### `pkill -f` killed its own shell
- **Problem:** `pkill -f "uvicorn app.main:app"` matched the shell running that command, so the whole step died with exit 144.
- **Worked:** find the process by its port with `ss -ltnp`, then kill that PID.

### Simulated people could have reached a real inbox
- **Problem:** with `CRUSTDATA_MODE=sim` and `EMAIL_LIVE=true`, invented people would be emailed to a real person as "live results".
- **Worked:** the mailer and Slack notifier refuse to send in simulator mode, whatever the other flags say. A test covers it.

### External profile data reached an `href`
- **Problem:** profile links come from outside our system. Jinja escaping stops HTML injection, but a `javascript:` URL survives escaping and would be a live link.
- **Worked:** only `http` and `https` links reach a rendered row. A test covers hostile names, titles and URLs.

### Replay misses stalled the pipeline
- **Problem:** a request with no recording returned a 503, which the client retried with backoff, wasting seconds on something retries can't fix.
- **Worked:** a dedicated `replay_miss` error type fails immediately and lands in the safe path.

### Demo reruns showed 0 credits
- **Problem:** caching identify and enrich is right for live reruns, but a second simulated run showed nearly 0 credits, which would misrepresent the real cost on the video.
- **Worked:** reset clears the response cache in simulator mode only. Live mode keeps it, because live credits are real.

### Long code lines broke the email layout
- **Problem:** in the gtm email, Python snippet lines inside `<pre>` pushed the table past 640px. The API tests all passed; only a screenshot showed it.
- **Worked:** `table-layout: fixed`, and code that wraps with `pre-wrap`. Horizontal scrolling inside email is unreliable anyway.

### One refused field could have failed every search
- **Problem:** we ask for `updated_at` and `start_date` only for the sales freshness line. The docs are unclear on whether search accepts them, and a 400 or field-level 403 would have failed every person search for every signup.
- **Worked:** on a field refusal, retry once without the optional fields, and store the request that worked so the emailed code still matches. It can't loop: required fields aren't removed.

### Pretty-printed Python was unreadable on a phone
- **Problem:** `pprint` lays nested dicts out in deep, uneven columns. It's correct Python, but the code is a core deliverable and it looked broken in the email.
- **Tried:** `json.dumps`. It reads well but writes `true` and `null`, which aren't Python.
- **Worked:** a small formatter (`snippets._literal`). Tests execute the generated code and compare the result to the original body, including quotes, backslashes, non-ASCII text and empty containers.

### Our word-stripper clipped research fields
- **Problem:** with no LLM, "Professor of Computer Science, natural language processing" became the query "Computer Science natural language". The first search for faculty was worse for it.
- **Worked:** split the headline into segments, remove role words, skip places, and take the last segment, since researchers tend to list their department first and their specific field after it.
- **Note:** we only saw this by reading a rendered email. Every test passed before and after.

### Naming a scratch script `email.py`
- **Problem:** a throwaway script called `email.py` shadowed Python's standard `email` module and crashed `urllib` with a circular import.
- **Worked:** renamed it.

## What this build still hasn't proved
Everything above ran against the simulator, the fake Anthropic server and mock delivery transports. Until these run for real, treat them as open:

- Every Crustdata request and response shape. `scripts/probe_api.py` checks them.
- Real Claude output quality and latency. The classifier has only run on rules and on canned answers.
- Real Resend and Slack delivery.
- The Docker image. Docker isn't installed on the build machine, so it has never been built.
