"""Command line.

    python -m profile_agent --email danqic@cs.princeton.edu --name "Danqi Chen"
"""

from __future__ import annotations

import argparse
import asyncio

from profile_agent.agent import ProfileAgent
from profile_agent.config import settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="profile_agent", description="Build user.md for a signup from their name and email")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name")
    parser.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], help="Claude effort (default: medium)")
    parser.add_argument("--max-credits", type=float, help="Crustdata credit cap for this run (default: 10)")
    parser.add_argument("--max-usd", type=float, help="Claude spend cap for this run (default: 5)")
    args = parser.parse_args()

    config = settings(effort=args.effort, max_credits=args.max_credits, max_usd=args.max_usd)
    agent = ProfileAgent(config, args.email, args.name)
    print(f"Profiling {args.email} (effort {config.effort}, cap {config.max_credits} credits, ${config.max_usd})")
    run = asyncio.run(agent.run())
    print(f"\n{run['status']} in {run['seconds']}s · {run['crustdata_credits']} Crustdata credits · ${run['claude_usd'] or 0:.2f} Claude")
    print(f"user.md: {run['user_md']}" if run["user_md"] else f"Error: {run['error']}")


if __name__ == "__main__":
    main()
