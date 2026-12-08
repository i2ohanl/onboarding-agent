"""Builds a ready-to-use agent from config: adapters, MongoDB stores, tools.

Shared by every client (the CLI now, the chat API in component 6), so they all
run the same agent the same way. Everything opened here is closed on exit.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial

from onboarding_agent.adapters.registry import build_adapters
from onboarding_agent.agent.stores.action_log import MongoActionLogStore
from onboarding_agent.agent.agent import Agent
from onboarding_agent.agent.stores.conversations import ConversationStore, MongoConversationStore
from onboarding_agent.agent.tools.base import ToolSetup
from onboarding_agent.agent.tools.catalog import build_tools
from onboarding_agent.config_loader import load_config, load_service_desk
from onboarding_agent.onboarding.service import OnboardingService
from onboarding_agent.onboarding.store import MongoPlanStore
from onboarding_agent.policies.audience import filterable_attributes
from onboarding_agent.policies.search import search_policies
from onboarding_agent.policies.store import MongoPolicyStore
from onboarding_agent.storage.mongo import connect


@dataclass(frozen=True)
class AgentRuntime:
    agent: Agent
    conversations: ConversationStore
    onboarding: OnboardingService


@asynccontextmanager
async def open_agent(config_dir: str) -> AsyncIterator[AgentRuntime]:
    """Raises ConfigError (bad config, missing API key) before opening anything, and a store
    error if MongoDB isn't reachable."""
    company, blueprint = load_config(config_dir)
    service_desk = load_service_desk(config_dir, company)
    adapters = build_adapters(company)
    client, db = connect()
    try:
        plans = MongoPlanStore(client, db)
        policies = MongoPolicyStore(client, db)
        conversations = MongoConversationStore(db)
        action_log = MongoActionLogStore(db)
        attributes = filterable_attributes(company.custom_fields)
        await plans.ensure_ready()
        await policies.ensure_ready(company.embeddings.dimensions, attributes)
        await conversations.ensure_ready()
        await action_log.ensure_ready()

        onboarding = OnboardingService(blueprint=blueprint, hr=adapters.hr, ticketing=adapters.ticketing,
                                       store=plans, timezone=company.timezone)
        search = partial(search_policies, embedder=adapters.embeddings, store=policies, attributes=attributes)
        agent = Agent(
            llm=adapters.llm, 
            tools=build_tools(ToolSetup(company=company, hr=adapters.hr, service_desk=service_desk)), 
            company=company,
            hr=adapters.hr, 
            onboarding=onboarding, 
            email=adapters.email, 
            ticketing=adapters.ticketing,
            search=search, 
            action_log=action_log,
        )
        yield AgentRuntime(agent=agent, conversations=conversations, onboarding=onboarding)
    finally:
        await adapters.aclose()
        await client.close()
