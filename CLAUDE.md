# CLAUDE.md — Personal Onboarding Agent

Read this before changing anything. It records the principles, the scope boundary and the conventions for this repo.

## What this is
A personal AI agent that one company deploys on its own infrastructure. Each employee gets their own agent. **v1 = onboarding new hires + answering HR questions.** It is a learning project and a demo for a mentor: prefer clear, simple, well-structured code over completeness, and briefly explain key design decisions.

## Principles (non-negotiable)
1. **Company-configurable, not company-specific.** HR defines policies, the onboarding blueprint, connector settings and persona through config / the admin console. Never put company-specific logic in code. Demo company data lives only in `config/` and `seed/`.
2. **Company data stays inside the company.** Everything runs from Docker Compose. The LLM sits behind `LLMProvider` so a company can choose a no-retention API or a self-hosted model.
3. **Swappable integrations.** Agent and engine code depend only on the interfaces in `src/onboarding_agent/adapters/interfaces/`. Each external system gets an adapter registered in `adapters/registry.py`. Swapping a system = writing an adapter, never changing the agent.
4. **The agent actually onboards.** It follows a per-user plan, completes `agent_does` tasks through connectors, guides the user through `agent_guides` tasks, and hands `human_handles` tasks to people.
5. **Privacy split.** Org-owned data (employee record, onboarding task status, policies) may be shown to HR. User-owned data (conversation history, memory, persona overrides) is never visible to HR. Every persisted model declares `__data_owner__` (`DataOwner.ORG` / `DataOwner.USER`); org and user data live in separate MongoDB collections, and the data-access layer (not the API layer) enforces who can read what.
6. **Accuracy over personality.** Persona config is assembled *after* and *below* platform safety rules and company rules and can never override them. HR answers must cite the policy they came from. No relevant policy retrieved → say "I don't know" and escalate.
7. **Client-agnostic agent.** Chat is exposed as a stream of typed events (SSE), not raw markdown. Answer text stays "speakable": citations go in `citation` events, confirmations are protocol events with explicit accept/reject.

## Scope boundary
- In scope (v1): the 14 components listed in docs/build-plan.md.
- **Out of scope:** voice client, real email/calendar integrations (stubs only), Teams/Slack, any feature beyond onboarding + HR FAQ. Do not scaffold them beyond the existing stub interfaces.
- **Ask before adding any dependency or service** not already in `pyproject.toml` / the stack list in README.md.

## Conventions
- Python 3.12, managed with **uv** (`uv sync`, `uv run pytest`, `uv add <pkg>` only after approval). `src/` layout, package `onboarding_agent`.
- **One folder per feature.** Feature code lives in its own package (`policies/`, `onboarding/`, ...), and its models in the matching `models/<feature>/` sub-package. Models used by several features go in `models/core/`. Never add loose files to a shared folder. Small helpers used by several layers go in `utils/<concept>.py` (e.g. `utils/speech.py`): one concept per module, named for it, importing nothing else from this project.
- **Pydantic v2** for every domain/config model. Config models use `extra="forbid"` so typos in HR-edited YAML fail loudly.
- Config is YAML in `config/`. **Secrets never go in YAML**: config holds env-var *names* (`credentials_env`), resolved at startup by `config_loader.resolve_credentials`.
- Adapter layer layout: `interfaces/` holds the contracts; `providers/` holds the real implementations, one module per external system (`frappe_hr.py`, `anthropic_llm.py`), each translating that system only; `not_connected.py` holds the stand-ins for switched-off connectors; `wrappers/` implement an interface by wrapping another adapter to add behaviour every system of that kind needs (e.g. custom-field type conversion); `registry.py` is the only place that picks adapters and applies wrappers.
- Adapters are **async**. Interface methods:
  - reads return typed models (or `None` when not found) and raise `AdapterError` on integration failure, `NotConnectedError` when the connector is off;
  - writes return `ActionResult` (`completed` / `not_connected` / `failed`) with a short, speakable `message` in the agent's own voice (first person: "I couldn't…", never "the agent"); `failed` sets `retryable=True` only when trying again later could work (outage, rate limit).
- The LLM interface is provider-neutral (`adapters/interfaces/llm.py`). Provider-specific data needed to replay a turn (e.g. Claude thinking blocks) travels opaquely in `ChatMessage.provider_raw`; nothing outside the adapter reads it.
- LLM: the demo company runs on Anthropic `claude-haiku-5-5`, effort `medium`, refusal fallback off (Haiku has none), set in `config/company.yaml`. `LLMConfig`'s built-in default is still `claude-opus-5-5` for companies that don't set a model.
- Tests: pytest + pytest-asyncio (`asyncio_mode = "auto"`), respx for HTTP mocks. **No live network calls in tests.** Every component ships with tests. Exception: tests marked `integration` may reach services on localhost only (MongoDB, Ollama); they're deselected by default and run with `uv run pytest -m integration`.
- Keep modules small; one concept per file. Docstrings explain *why*, not *what*.
- **`TODO.md`** holds deferred decisions: unplanned issues found while reviewing or building that we chose not to handle yet. Add to it as soon as one comes up, and move or remove items when they're decided or done. Never put planned build-plan work there, except its "MVP plan" section, which is the current plan.

## Status
- Components 1–2 (models + adapters) — done and reviewed.
- Component 3 (policy ingestion + search) — done and reviewed. Embeddings: Ollama `qwen3-embedding:4b` (native on the dev Mac for GPU); MongoDB `mongodb-atlas-local` via `docker-compose.yml`.
- Component 4 (onboarding engine) — done and reviewed. Demo HR is the MongoDB adapter (`mongo_hr.py`), which starts from `seed/employees.yaml`; try it on the HR page.
- Integration tests (`uv run pytest -m integration`) talk to local MongoDB/Ollama only and are opt-in; the default run stays offline.
- Component 5 (agent core) — done and reviewed. Try it with `onboarding_agent.agent.cli` (needs `ANTHROPIC_API_KEY` via `uv run --env-file .env`). Per-employee persona overrides arrive with component 10.
- Demo service desk (`file` ticketing adapter, `var/demo-tickets.json`) — done and reviewed. Laptop handoffs open real tickets; resolve them with `scripts/demo_desk.py`. Part of making the demo's tasks more varied before the chat API.
- Service desk requests (`config/service_desk.yaml`, owned by IT; tools `raise_service_request` and `get_my_requests`) — done and reviewed. Not part of the onboarding plan.
- **Current work: the MVP plan in `TODO.md`** (from 2026-12-28): web pages instead of terminal commands, then deployment. It comes before the remaining components in `docs/build-plan.md`; component 6 (initiative) stays parked.
- Web app (`api/`, FastAPI, plain HTML pages) — built: sign-in with one-time codes from HR (`accounts/`), an HR page that generates those codes, manages onboarding plans (`api/plans.py`) and adds new hires (`api/employees.py`), and the employee chat (streamed, component 7). Run it with `uv run --env-file .env uvicorn onboarding_agent.api.app:app --reload`; create the first HR account with `onboarding_agent.onboarding.cli invite-hr <email>`.
- Terminal commands are temporary: each is removed when a page replaces it (`invite-hr` stays).
- Next: finish the chat page (step 5 of the MVP plan).
