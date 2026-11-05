"""The long-lived objects one process shares."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from collections.abc import Coroutine

from app.config import Settings
from app.crustdata.client import CrustdataClient
from app.delivery.mail import Mailer
from app.delivery.slack import SlackNotifier
from app.llm import LLM


@dataclass
class Services:
    settings: Settings
    client: CrustdataClient
    llm: LLM
    mailer: Mailer
    slack: SlackNotifier
    tasks: set[asyncio.Task] = field(default_factory=set)
    pill_locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def spawn(self, coroutine: Coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)  # The event loop only keeps a weak reference.
        task.add_done_callback(self.tasks.discard)
        return task

    async def drain(self) -> None:
        while self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)


def build_services(settings: Settings) -> Services:
    return Services(
        settings=settings,
        client=CrustdataClient(settings),
        llm=LLM(settings),
        mailer=Mailer(settings),
        slack=SlackNotifier(settings),
    )
