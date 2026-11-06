"""Builds user.md for a signup in three steps.

1. Collect (code, no model): every Crustdata call and the free lookups, in two parallel waves.
   Company data is cached by Crustdata company id.
2. Research (Claude Code, a lighter model): one round of web lookups to fill gaps. If code couldn't
   match the person, the researcher finds them, using Crustdata through its MCP server with the exact
   request shapes in its prompt; code then fetches that person's profile.
3. Write (one Claude call, no tools): turns everything into user.md.

Code then stamps the generation time, appends the sources table (each source with the time its
data was fetched) and scrubs contact details. The content rules live in the prompts only; nothing
is refused or rewritten, and the run ends when the file is written.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    ResultMessage,
    ToolUseBlock,
    create_sdk_mcp_server,
    query,
    tool,
)

from profile_agent.collect import Collected, add_person, collect, current_roles, finish_web, person_name, profile_url
from profile_agent.config import CRUSTDATA_MCP_URL, OUTPUT_DIR, Settings, claude_env, email_slug
from profile_agent.crustdata import Client
from profile_agent.guard import blocked_url, check_script
from profile_agent.render import finish, iso, prune, sources_for_writer, sources_table

EXECUTE = "mcp__crustdata__execute"
BUILTIN_TOOLS = ["WebSearch", "WebFetch", "ListMcpResourcesTool", "ReadMcpResourceTool"]
LOG_OUTPUT = 20_000  # characters of each tool result kept in run.json

# Every Crustdata source that can say something about a person or their employer. Each must be
# called, or skipped with a reason, before the file is saved.
REQUIRED = {
    "person_search": "find the profile: name plus the email's domain as employer or school",
    "person_enrich": "full profile, with dev_platform_profiles and research_profiles",
    "company_identify": "resolve the email's domain or the current employer to a company id (free)",
    "company_enrich": "employer profile by company id: headcount, funding, hiring, news, taxonomy",
    "job_search": "the employer's open roles",
    "social_post_search": "posts by the person and by their employer (0.5 credits a post, keep limits small)",
    "web_search_live": "Crustdata's own web search, with sources set (web, news, scholar-articles, ai)",
}
ENDPOINT = {
    "person_search": "/person/search", "person_enrich": "/person/enrich",
    "company_identify": "/company/identify", "company_enrich": "/company/enrich", "job_search": "/job/search",
    "social_post_search": "/social_post/search", "web_search_live": "/web/search/live", "web_enrich_live": "/web/enrich/live",
    "company_search": "/company/search", "dev_platform_enrich": "/person/dev_platform/enrich", "employee_review_enrich": "/company/employee_review/enrich",
}
OTHER_PEOPLE = re.compile(r"namesake|same name|(other|different|another) (people|persons?|researchers?|profiles?|individuals?|candidates?) (named|with)", re.I)
PRONOUNS = re.compile(r"\b(he|his|him|she|her|hers)\b", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\w/.-])\+?\d[\d ()-]{8,}\d(?![\w/-])")

TEMPLATE = """---
schema: "user-profile/v1"
email: "<email>"
name_given: "<name given>"
name: ""
headline: ""
current_title: ""
current_company: ""
company_domain: ""
location: ""
linkedin_url: ""
github_url: ""
x_url: ""              # the person's X account, only if confirmed
company_x_url: ""      # the employer's X account
homepage_url: ""
scholar_url: ""
crustdata_person_id: ""
crustdata_company_id: ""
persona: ""            # one line: who they are professionally
---

# <Name>

<Three or four sentences for the next agent.>

Matched on: <one line: which profile was used and why it fits this email>

## Current role
## Company
## Experience
## Education
## Skills and projects
## Online presence
## Recent activity
## Conflicts and caveats
## Checked, nothing found"""

SYSTEM = """You build a profile of a person who just signed up, for another agent to read. You get their name and email. Gather all the useful professional context you can, quickly, then save it with `save_user_md`.

Tools
- `email_lookup` (free, call it first): the email's domain type, any Gravatar profile, and GitHub commits authored with this email.
- Crustdata, through the MCP server's `execute` tool, which runs a plain-JavaScript script whose only I/O is `await callTool(name, params)`. Scripts must start with a `// model query:` comment. Use `get_schema` if you're unsure of a tool's fields. Good path: `person_search` on the name plus the email's domain (current employer or school), then `person_enrich` on the profile URL with `dev_platform_profiles` and `research_profiles`, then `company_enrich` by company id for a company (not for a university). Do independent calls together in one script. Crustdata's `web_search_live` needs `sources` set, such as ["web"]. Contact data, watcher changes, batch jobs and live people/company/job/social endpoints are blocked. Credits are capped at {max_credits}.
- `WebSearch` and `WebFetch`: the person's homepage, university or company pages, GitHub (api.github.com), research (api.openalex.org, pub.orcid.org) and press. People-search sites, contact brokers and linkedin.com are blocked.

Use Crustdata exhaustively, then the web to fill gaps. These Crustdata tools are all required, each either called or skipped with a reason in `save_user_md`'s `skipped` list (for example, company_enrich and job_search when there is no employer):
{required}
Be fast about it: put independent calls in the same script and run them with Promise.all, so the whole Crustdata pass takes two or three scripts. Use small limits on searches and posts.

def summary_for_research(c: Collected) -> dict[str, Any]:
    """What code found, in brief: enough to know what's missing, without the raw outputs."""
    person = c.person or {}
    lookup = next((s.output for s in c.sources if s.tool == "email_lookup" and isinstance(s.output, dict)), {})
    return {
        "name_given": c.name, "email": c.email, "email_domain_type": lookup.get("domain_type"),
        "employer_from_email_domain": c.company_name, "match": c.match, "match_note": c.match_note,
        "matched_profile": prune({
            "name": person_name(person), "headline": (person.get("basic_profile") or {}).get("headline"),
            "profile_url": profile_url(person), "current_roles": [r.get("name") or r.get("company_name") for r in current_roles(person)],
        }) if c.person else None,
        "github_from_email": [x.get("github_url") for x in ((lookup.get("github") or {}).get("commits_by_this_email") or [])][:1],
        "x_handles": c.x,
        "pages_already_fetched": [s.request for s in c.sources if s.tool == "web.page"],
    }


class Spend:
    """Credits spent so far, readable while the run is going: `agent.budget.spent`."""

    def __init__(self, agent: "ProfileAgent") -> None:
        self.agent = agent

    @property
    def spent(self) -> float:
        collected = sum(c.credits for c in list(self.agent.client.calls) if not c.cached)
        researched = sum(v["credits"] for v in self.agent.research_endpoints.values())
        return round(collected + researched, 4)


class ProfileAgent:
    """One signup: the name and email in, user.md and run.json out, in output/<email>/.

    While it runs, the pipeline (app/pipeline/react_profiles.py) reads three things:
    `log` (every step, for live progress), `budget.spent` (credits so far) and `saved`
    (the user.md path, set the moment the file is written).
    """

    def __init__(self, settings: Settings, email: str, name: str | None) -> None:
        self.settings = settings
        self.email = email.strip()
        self.name = (name or "").strip()
        self.out_dir = OUTPUT_DIR / email_slug(self.email)
        self.log: list[dict[str, Any]] = []
        self.research_log = self.log  # research steps and Crustdata calls share one progress log
        self.client = Client(settings, on_call=self._log_call)
        self.research_endpoints: dict[str, dict[str, float]] = {}
        self.pending: dict[str, dict[str, Any]] = {}
        self.findings: dict[str, Any] | None = None
        self.budget = Spend(self)
        self.saved: Path | None = None

    def _log_call(self, call: Any) -> None:
        self.log.append({"tool": call.tool, "crustdata_tools": [call.tool], "input": call.request,
                         "allowed": True, "cached": call.cached, "at": call.fetched_at})

    # ---- Research step ----

    async def before_tool(self, input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        name, tool_input = input_data["tool_name"], input_data.get("tool_input") or {}
        entry: dict[str, Any] = {"tool": name.replace("mcp__", ""), "at": time.time()}
        reason = None
        if name == EXECUTE:
            verdict = check_script(str(tool_input.get("code") or ""))
            reason = None if verdict.allowed else verdict.reason
            entry.update(input=tool_input.get("code"), crustdata_tools=verdict.tools)
        elif name == "WebFetch":
            reason = blocked_url(str(tool_input.get("url") or ""))
            entry.update(input=tool_input.get("url"))
        else:
            entry.update(input=tool_input)
        entry.update(allowed=reason is None, reason=reason)
        self.research_log.append(entry)
        if tool_use_id:
            self.pending[tool_use_id] = entry
        if reason:
            return {"hookSpecificOutput": {"hookEventName": input_data["hook_event_name"], "permissionDecision": "deny", "permissionDecisionReason": reason}}
        return {}

    async def after_tool(self, input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        entry = self.pending.pop(tool_use_id or "", None)
        if entry is not None:
            entry.update(output=json.dumps(input_data.get("tool_response"), default=str)[:LOG_OUTPUT], seconds=round(time.time() - entry["at"], 2))
        if input_data["tool_name"] == EXECUTE:
            self._count_endpoints(input_data.get("tool_response"))
        return {}

    async def after_submit(self, input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        """Ends the research session the moment findings are in, so no closing message is generated."""
        return {"continue_": False, "stopReason": "findings submitted"} if self.findings is not None else {}

    def _count_endpoints(self, response: Any) -> None:
        """Adds up the execute result's credits.byEndpoint: {"/person/search": {"requests": 1, "credits": 0.39}}."""
        def walk(node: Any) -> None:
            if isinstance(node, str) and "byEndpoint" in node:
                try:
                    walk(json.loads(node))
                except ValueError:
                    pass
            elif isinstance(node, dict):
                by = node.get("byEndpoint")
                if isinstance(by, dict):
                    for path, stats in by.items():
                        row = self.research_endpoints.setdefault(path, {"requests": 0, "credits": 0.0})
                        row["requests"] += stats.get("requests") or 0
                        row["credits"] = round(row["credits"] + float(stats.get("credits") or 0), 4)
                    return
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
        walk(response)

    def research_server(self) -> Any:
        @tool("submit_findings", "Submit what you found. This ends your work.", {
            "type": "object",
            "properties": {
                "matched_on": {"type": "string", "description": "One line: which profile this is and why it fits the email"},
                "linkedin_url": {"type": "string", "description": "Only if you found the person's Crustdata profile and are sure"},
                "crustdata_person_id": {"type": "string"},
                "findings": {"type": "array", "items": {
                    "type": "object",
                    "properties": {"fact": {"type": "string"}, "source": {"type": "string"}, "date": {"type": "string"}},
                    "required": ["fact", "source"], "additionalProperties": False,
                }},
                "conflicts": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["matched_on", "findings"],
        })
        async def submit(args: dict[str, Any]) -> dict[str, Any]:
            self.findings = args
            return {"content": [{"type": "text", "text": "Received."}]}

        return create_sdk_mcp_server(name="research", version="1.0.0", tools=[submit])

    async def research(self, c: Collected) -> dict[str, Any]:
        matched = c.person is not None
        task = (MATCHED_TASK.format(why=c.match_note) if matched
                else FIND_TASK.format(why=c.match_note, examples=REQUEST_EXAMPLES))
        servers: dict[str, Any] = {"research": self.research_server()}
        allowed = [*WEB_TOOLS, SUBMIT]
        if not matched:
            servers["crustdata"] = {"type": "http", "url": CRUSTDATA_MCP_URL,
                                    "headers": {"Authorization": f"Bearer {self.settings.crustdata_api_key}"}}
            allowed.append(EXECUTE)
        watched = f"{EXECUTE}|WebFetch|WebSearch"
        options = ClaudeAgentOptions(
            model=self.settings.research_model, effort=self.settings.research_effort,
            system_prompt=RESEARCH_SYSTEM.format(match_task=task),
            mcp_servers=servers, strict_mcp_config=True, setting_sources=[],
            tools=WEB_TOOLS, allowed_tools=allowed,
            disallowed_tools=["mcp__crustdata__feedback", "mcp__crustdata__get_schema", "mcp__crustdata__list_tools"],
            permission_mode="dontAsk",
            hooks={
                "PreToolUse": [HookMatcher(matcher=watched, hooks=[self.before_tool], on_failure="block")],
                "PostToolUse": [HookMatcher(matcher=watched, hooks=[self.after_tool]), HookMatcher(matcher=SUBMIT, hooks=[self.after_submit])],
            },
            max_turns=self.settings.max_turns, max_budget_usd=self.settings.max_usd,
            cwd=str(self.out_dir), env=claude_env(self.settings),
        )
        result: ResultMessage | None = None
        async with ClaudeSDKClient(options=options) as client:
            await client.query(json.dumps(summary_for_research(c), indent=1))
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, ToolUseBlock):
                            print(f"  research → {block.name.replace('mcp__', '')}")
                elif isinstance(message, ResultMessage):
                    result = message
        return {"usd": getattr(result, "total_cost_usd", None) or 0.0, "turns": getattr(result, "num_turns", None)}

    # ---- Write step ----

    async def write(self, c: Collected) -> tuple[str, dict[str, Any]]:
        options = ClaudeAgentOptions(
            model=self.settings.write_model, effort=self.settings.write_effort,
            system_prompt=WRITE_SYSTEM.format(template=TEMPLATE), tools=[], allowed_tools=[],
            permission_mode="dontAsk", setting_sources=[], strict_mcp_config=True, max_turns=2,
            max_budget_usd=self.settings.max_usd, cwd=str(self.out_dir), env=claude_env(self.settings),
        )
        prompt = (f"Name given: {self.name}\nEmail: {self.email}\n"
                  f"Matched on (from collection): {(self.findings or {}).get('matched_on') or c.match_note}\n\n"
                  f"Sources:\n\n{sources_for_writer(c, self.findings)}\n\nWrite user.md now.")
        result: ResultMessage | None = None
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, ResultMessage):
                result = message
        text = (getattr(result, "result", None) or "").strip()
        return text, {"usd": getattr(result, "total_cost_usd", None) or 0.0, "turns": getattr(result, "num_turns", None),
                      "error": None if text else (getattr(result, "subtype", None) or "no output")}

    # ---- The run ----

    async def run(self) -> dict[str, Any]:
        started = time.perf_counter()
        generated_at = time.time()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        timings: dict[str, float] = {}
        error = None
        saved: Path | None = None
        research_stats: dict[str, Any] = {}
        write_stats: dict[str, Any] = {}
        c: Collected | None = None
        try:
            t = time.perf_counter()
            c = await asyncio.to_thread(collect, self.email, self.name, self.client, self.settings.use_cache)
            timings["collect"] = round(time.perf_counter() - t, 1)
            print(f"  collected in {timings['collect']}s · match: {c.match}")

            # The researcher starts now, while Crustdata's slow web searches are still running.
            t = time.perf_counter()
            research_stats = await self.research(c)
            timings["research"] = round(time.perf_counter() - t, 1)
            if c.person is None and self.findings and self.findings.get("linkedin_url"):
                t = time.perf_counter()
                await asyncio.to_thread(add_person, c, self.findings["linkedin_url"], self.findings.get("crustdata_person_id"))
                timings["collect_person"] = round(time.perf_counter() - t, 1)
            t = time.perf_counter()
            await asyncio.to_thread(finish_web, c)
            timings["wait_web_search"] = round(time.perf_counter() - t, 1)

            t = time.perf_counter()
            markdown, write_stats = await self.write(c)
            timings["write"] = round(time.perf_counter() - t, 1)
            if markdown:
                table = sources_table(c, self.research_log, self.research_endpoints)
                saved = self.out_dir / "user.md"
                saved.write_text(finish(markdown, c, table, generated_at))
                self.saved = saved
            else:
                error = f"The writer returned nothing ({write_stats.get('error')})"
        except Exception as exc:  # noqa: BLE001 - record any failure in run.json, then re-raise for the CLI.
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if c is not None and c.background is not None:
                c.background.shutdown(wait=False, cancel_futures=True)
            crustdata_credits = self.budget.spent
            summary = {
                "email": self.email, "name": self.name, "status": "saved" if saved else "error", "error": error,
                "user_md": str(saved) if saved else None, "generated_at": iso(generated_at),
                "seconds": round(time.perf_counter() - started, 1), "timings": timings,
                "claude_usd": round((research_stats.get("usd") or 0) + (write_stats.get("usd") or 0), 4),
                "crustdata_credits": crustdata_credits,
                "models": {"research": f"{self.settings.research_model} ({self.settings.research_effort})",
                           "write": f"{self.settings.write_model} ({self.settings.write_effort})"},
                "match": {"how": c.match if c else None, "note": c.match_note if c else None,
                          "researcher": (self.findings or {}).get("matched_on")},
                "crustdata_calls": [{"tool": k.tool, "endpoint": k.endpoint, "request": k.request, "error": k.error,
                                     "credits": 0 if k.cached else k.credits, "cached": k.cached,
                                     "fetched_at": iso(k.fetched_at), "seconds": k.seconds} for k in self.client.calls],
                "other_sources": [{"tool": s.tool, "request": s.request, "error": s.error, "fetched_at": iso(s.fetched_at)} for s in (c.sources if c else [])],
                "research_calls": self.research_log, "research_crustdata_endpoints": self.research_endpoints,
                "x_handles": c.x if c else None,
                "findings": self.findings,
            }
            (self.out_dir / "run.json").write_text(json.dumps(summary, indent=1, default=str))
        return summary
