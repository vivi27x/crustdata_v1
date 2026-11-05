# Profile agent

Takes a signup's **name and email** and writes **`user.md`**: everything Crustdata and the open web say about that person professionally, with a source on every fact. Another agent reads the file next.

It runs on Claude Code through the Claude Agent SDK, so Claude Code supplies the agent loop: think, call a tool, read the result, repeat.

## Run it

```bash
python3 -m venv profile_agent/.venv
profile_agent/.venv/bin/pip install -r profile_agent/requirements.txt
profile_agent/.venv/bin/python -m profile_agent --email danqic@cs.princeton.edu --name "Danqi Chen"
```

Keys are read from the repo's `.env`:

| Variable | Needed | What for |
|---|---|---|
| `CRUSTDATA_API_KEY` | Yes | Crustdata's MCP server |
| `ANTHROPIC_API_KEY` | Yes | Claude |
| `ANTHROPIC_WORKSPACE_ID` | Only if the Anthropic key isn't scoped to a workspace | Sent as the `anthropic-workspace-id` header |

Optional settings, as flags or in `.env`:

| Flag | `.env` | Default |
|---|---|---|
| `--effort` | `PROFILE_EFFORT` | `medium` |
| `--max-credits` | `PROFILE_MAX_CREDITS` | 10 Crustdata credits |
| `--max-usd` | `PROFILE_MAX_USD` | $5 of Claude usage |
| | `PROFILE_MAX_TURNS` | 60 |
| | `PROFILE_MODEL` | `claude-opus-5-5` |

From Python:

```python
import asyncio
from profile_agent.agent import ProfileAgent
from profile_agent.config import settings

run = asyncio.run(ProfileAgent(settings(), "danqic@cs.princeton.edu", "Danqi Chen").run())
print(run["user_md"])
```

## Input

| Field | Required | Notes |
|---|---|---|
| `email` | Yes | The signup's email. Its domain is the main clue to employer or university. |
| `name` | Recommended | The name given at signup. Without it the agent relies on the email alone. |

## Output

Two files, in `profile_agent/output/<email>/`. That folder is gitignored, because it holds real people's data.

| File | For | Contents |
|---|---|---|
| `user.md` | The next agent | The profile, in the format below |
| `run.json` | Debugging and cost | Status, timings, Claude cost, Crustdata credits by endpoint, every tool call with its input, output and guard decision |

A new run for the same email overwrites both.

### `user.md` format

YAML frontmatter with fixed keys (an empty string when unknown), then the same headings in the same order every time:

```markdown
---
schema: "user-profile/v1"
email: "danqic@cs.princeton.edu"
name_given: "Danqi Chen"
name: "Danqi Chen"
headline: ""
current_title: "Associate Professor of Computer Science"
current_company: "Princeton University"
company_domain: "princeton.edu"
location: "Princeton, New Jersey, United States"
linkedin_url: ""
github_url: "https://github.com/danqi"
homepage_url: "https://www.cs.princeton.edu/~danqic/"
scholar_url: ""
crustdata_person_id: ""
crustdata_company_id: ""
persona: "NLP professor at Princeton working on language models"
---

# Danqi Chen

Three or four sentences for the next agent.

Matched on: one line saying which profile was used and why it fits this email

## Current role
- Associate Professor of Computer Science at Princeton [https://www.cs.princeton.edu/~danqic/]
## Company
## Experience
## Education
## Skills and projects
## Online presence
## Recent activity
## Conflicts and caveats
## Checked, nothing found

## Crustdata APIs used
| Endpoint | Requests | Credits |
|---|---|---|
| `/person/search` | 2 | 0.66 |
| `/person/identify` | called | 0 (free, refused or empty) |

Skipped:
- `company_enrich`: the employer is a university
```

Each heading has bullets, or `- Nothing found` when empty. Every bullet ends with its source in square brackets: a Crustdata tool and field (`[person_enrich · experience.employment_details.current[0] · 2025-12]`) or a URL.

The agent writes everything above "Crustdata APIs used". That section is added by code, from Crustdata's own per-endpoint billing, plus any required tool the agent skipped and why.

The file never contains:
- Other people with the same name. The save is refused while it mentions any.
- Contact details. Every email except the signup's, and every phone number, is replaced with `[email removed]` or `[number removed]`.
- Gendered pronouns. The person is referred to by name or as "they"; the first save that uses he/she is refused once.

## How it works

1. **Email lookup** (free, our own tool): the email's domain type (work, personal, academic, disposable), any Gravatar profile, and GitHub commits authored with this exact email.
2. **Crustdata, through its MCP server.** Claude writes short JavaScript scripts that call Crustdata tools, and the server runs them. All eight of these are required, each one called or skipped with a reason:

   | Tool | Gives |
   |---|---|
   | `person_identify` | Reverse lookup on the email (a 403 on the current key) |
   | `person_search` | The profile, by name plus the email's domain as employer or school |
   | `person_enrich` | The full profile, with GitHub (`dev_platform_profiles`) and papers (`research_profiles`) |
   | `company_identify` | The employer's company id (free) |
   | `company_enrich` | The employer: headcount, funding, hiring, news (usually skipped for universities) |
   | `job_search` | The employer's open roles |
   | `social_post_search` | Posts by the person and the employer |
   | `web_search_live` | Crustdata's web search |

3. **The open web**, through Claude Code's `WebSearch` and `WebFetch`: homepage, university or company pages, GitHub, OpenAlex, ORCID and press.
4. **Save**: Claude calls `save_user_md` with the whole file. Code checks it, appends the APIs table, scrubs contact details and writes it.

### Guardrails

| Where | What it does |
|---|---|
| Before every Crustdata script (`guard.py`) | Blocks contact data (emails, phones), creating or changing watchers, batch jobs, live people/company/job/social endpoints, any tool not on the allowlist, tool names that aren't string literals, and any script once the credit cap is spent |
| Before every `WebFetch` | Blocks people-search sites, contact brokers and LinkedIn |
| On save | Refuses the file until all required Crustdata tools were called or skipped, and while it mentions other people with the name |
| On write | Scrubs every email but the signup's, and every phone number |

The agent never sees the API keys, and Crustdata's `feedback` tool (which sends reports to Crustdata) is turned off.

## Files

| File | Job |
|---|---|
| `__main__.py` | Command line |
| `agent.py` | The prompt and template, the hooks, the `email_lookup` and `save_user_md` tools, the run |
| `guard.py` | Crustdata script checks, the credit cap, the blocked-site list |
| `lookups.py` | The free email lookups (domain type, Gravatar, GitHub) |
| `config.py` | Settings and paths |

The domain lists come from the repo's `app/data/`.

## Performance

On 10 public researchers (five pairs sharing a name), every profile came out with the right person and affiliation:

| Measure | Average |
|---|---|
| Time | 128 s |
| Claude cost | $0.44 |
| Crustdata credits | 1.9 |
| File size | 7.5 KB |

About three-quarters of the time is Claude generating: planning calls and writing the file, which is about 8 KB. The rest is tools running.

## Known issues

- **`same name` false positive:** the other-people check also matches "same name" when it describes this person, for example "Matched on: same name, current professor at …". That can cause several refused saves in a row. In one run it added 145 s.
- **A refused save is costly:** the agent rewrites the whole file, about 20 s each time.
- **No identity confirmation:** if Crustdata and the web both point to a namesake, the file describes the namesake. The "Matched on" line says why the profile was chosen.
- **Credit cap can overshoot:** it's checked between scripts, so one script can go past it.
