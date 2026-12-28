# Personal Onboarding Agent (v1)

A personal AI agent that a company runs on its own infrastructure. Every employee gets their own agent; in v1 it onboards new hires and answers HR questions with cited policies.

> Status: components 1–3 (models, adapters, policy ingestion and search) are done; components 4 (onboarding engine) and 5 (agent core) are implemented and awaiting review. Everything else below is the plan.

## Quick start

**Showing the demo?** See [docs/demo.md](docs/demo.md): `./scripts/demo_reset.sh` resets everything, then a step-by-step walkthrough.

```bash
cp .env.example .env   # fill in keys (only needed from component 5 on)
uv sync
uv run pytest                                      # unit tests, fully offline
uv run python -m onboarding_agent.check_config     # validate config/company.yaml, blueprint.yaml, service_desk.yaml
```

Policy search (component 3) also needs MongoDB and Ollama running locally:

```bash
docker compose up -d --wait                        # MongoDB with vector search (first run downloads ~2 GB)
brew install ollama && ollama pull qwen3-embedding:4b   # native on a Mac, so it can use the GPU
uv run python -m onboarding_agent.policies.cli ingest seed/policies/policies.yaml
uv run python -m onboarding_agent.policies.cli search "How much holiday do I get?" --attr location=London --attr employment_type=full_time
uv run pytest -m integration                       # tests against local MongoDB/Ollama (localhost only)
```

Onboarding (component 4) needs only MongoDB. The demo's HR system is `seed/employees.yaml`, and its service desk is a JSON file (`var/demo-tickets.json`, gitignored): creating a plan opens the laptop ticket there, and you play IT with the demo desk CLI:

```bash
uv run python -m onboarding_agent.onboarding.cli create HR-EMP-00001       # HR starts onboarding for Priya
uv run python -m onboarding_agent.onboarding.cli show HR-EMP-00001         # her plan: status, blocked, due, problems
uv run python -m onboarding_agent.onboarding.cli complete HR-EMP-00001 welcome-chat --as employee
uv run python -m onboarding_agent.onboarding.cli skip HR-EMP-00001 read-handbook --hr-id hr-anna
uv run python -m onboarding_agent.onboarding.cli events HR-EMP-00001       # what happened, who did it
uv run python -m onboarding_agent.onboarding.cli list                      # every plan

uv run python scripts/demo_desk.py list                                   # open tickets (--all for resolved too)
uv run python scripts/demo_desk.py resolve DESK-1                         # IT resolves it; the next `show` marks laptop-setup done
```

Chat with an employee's agent (component 5) needs MongoDB, Ollama with the policies ingested, a plan created as above, and `ANTHROPIC_API_KEY` in `.env`:

```bash
uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001         # resumes Priya's latest conversation
uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001 --new   # starts a new one
```

Try: "How much holiday do I get?" (a cited answer), "What's on my plan?", "I've met you now, tick that off", "I'm a medium and vegetarian" (a confirmation: answer `y` or `n`), "Does the company pay for my gym?" (no policy: offers to escalate; email is off, so you get the People Team's contact details).

## Architecture

```mermaid
flowchart LR
    subgraph Clients
        WEB["Employee web app (PWA)<br/>chat · avatar · progress · confirmations"]
        ADMIN["HR admin console<br/>(role-based view, same app)"]
        VOICE["Future voice / avatar client"]:::future
    end

    subgraph API["FastAPI"]
        REST["REST: plan, memory,<br/>progression, admin"]
        SSE["Chat stream (SSE)<br/>typed events"]
        CONF["POST confirmations<br/>accept / reject"]
    end

    subgraph Core["Agent core"]
        LOOP["Tool-calling loop"]
        PROMPT["Prompt assembly<br/>safety → company rules → persona<br/>→ onboarding state → user memory"]
        TOOLS["Tools (in-process)<br/>name · schema · read/write"]
    end

    subgraph Domain
        ENGINE["Onboarding engine<br/>blueprint → per-user plan<br/>deadlines · nudges"]
        RAG["Policy retrieval<br/>filtered by employee profile"]
        PROG["Progression<br/>(event-driven XP)"]
        BUS(("Domain events"))
    end

    subgraph Adapters["Adapter layer (interfaces)"]
        HR["HRProvider"]
        TKT["TicketingProvider"]
        LLM["LLMProvider"]
        EML["EmailProvider (stub)"]
        CAL["CalendarProvider (stub)"]
    end

    subgraph Data["MongoDB (one DB, split collections)"]
        ORG[("Org-owned<br/>employees · plans · policies+vectors · action log")]
        USR[("User-owned<br/>conversations · memory · persona overrides")]
    end

    FRAPPE["Frappe HR"]
    JIRA["Jira Service Mgmt"]
    CLAUDE["Anthropic API<br/>(or self-hosted model)"]

    WEB --> REST & SSE & CONF
    ADMIN --> REST
    VOICE -.-> SSE
    SSE --> LOOP
    CONF --> LOOP
    LOOP --> PROMPT
    LOOP --> TOOLS
    LOOP --> LLM
    TOOLS --> ENGINE & RAG & HR & TKT & EML & CAL
    ENGINE --> BUS --> PROG
    ENGINE --> HR
    ENGINE --> ORG
    RAG --> ORG
    LOOP --> USR
    PROG --> USR
    HR --> FRAPPE
    TKT --> JIRA
    LLM --> CLAUDE

    classDef future stroke-dasharray: 5 5;
```

**How a request flows:** the client opens an SSE stream → the agent core assembles the system prompt from layered sources → calls the `LLMProvider` → when the model asks for a tool, the core runs the matching in-process tool. Read tools run immediately; write tools first emit a `confirmation_request` event and wait for the user's accept/reject. Tools talk only to adapter interfaces, so swapping Frappe for another HR system means writing one new adapter.

## Stack

| Piece | Used for |
|---|---|
| Python 3.12, managed with uv | Everything we write. Dependencies are in `pyproject.toml` |
| Pydantic v2, PyYAML | Domain and config models; company config files |
| httpx | HTTP adapters (Frappe HR, Ollama) |
| Anthropic API (`anthropic`) | Default `LLMProvider` |
| MongoDB (`pymongo`; `mongodb-atlas-local` for vector search) | Org-owned and user-owned collections, policy vectors |
| Ollama | Local embeddings for policy search (`qwen3-embedding`). Runs natively on a Mac in development so it can use the GPU |
| pypdf, python-docx | Reading uploaded PDF and DOCX policies |
| pytest, pytest-asyncio, respx | Tests (no live network calls) |

## Repo structure

```
onboarding-agent/
├── CLAUDE.md                     # principles + conventions for future sessions
├── config/                       # company-editable config (demo company: Larkspur Analytics)
│   ├── company.yaml              #   connectors, LLM, escalation, rules, persona, progression
│   ├── blueprint.yaml            #   onboarding blueprint (11 tasks, all three modes)
│   └── service_desk.yaml         #   requests the agent may raise (apps, security groups, hardware); owned by IT
├── src/onboarding_agent/
│   ├── models/                   # [1] Pydantic domain + config models, one sub-package per feature
│   │   ├── core/                 #   shared by several features
│   │   │   ├── common.py         #     DataOwner, StrictModel, Conditions (shared audience filter)
│   │   │   ├── attributes.py     #     attribute vocabulary: standard + custom field defs, condition checks
│   │   │   ├── employee.py       #     Employee + custom-field value coercion/validation
│   │   │   ├── actor.py          #     who made a change: employee / agent / hr / system
│   │   │   └── events.py         #     domain events + the fixed catalog of event types
│   │   ├── company/company.py    #   CompanyConfig, LLM + connector config
│   │   ├── onboarding/           #   blueprint.py: blueprint + graph & deadline validation;
│   │   │                         #   plan.py: an employee's plan (tasks, status, handoff, problem)
│   │   ├── agent/                #   events.py: typed events a turn produces; action_log.py: org-owned log of writes;
│   │   │                         #   conversation.py: history + pending confirmation (user-owned); citations.py: [P1] refs
│   │   ├── policies/policy.py    #   PolicyDocument (re-upload replaces; no versions in v1)
│   │   ├── service_desk/catalog.py # request types and their options (from service_desk.yaml)
│   │   ├── persona/              #   persona.py: Persona, limits, overrides; memory.py: user memory (user-owned)
│   │   ├── progression/progression.py # XP rules and levels (config)
│   │   └── accounts/account.py   #   who can sign in: email, roles, link to the employee record
│   ├── agent/                    # [5] agent core
│   │   ├── platform_rules.py     #   first prompt layer: accuracy, citations, privacy, speakable text
│   │   ├── prompt.py             #   system prompt layers (stable) + per-turn context note (changing)
│   │   ├── agent.py              #   the tool loop: send() / answer() -> stream of typed events
│   │   ├── citation_filter.py    #   streamed text -> speakable text + citation events
│   │   ├── stores/               #   MongoDB, one store per privacy owner
│   │   │   ├── conversations.py  #     user-owned: conversations (reads always per employee)
│   │   │   └── action_log.py     #     org-owned: the action log
│   │   ├── wiring.py             #   config -> a ready agent (shared by the CLI and, later, the chat API)
│   │   ├── cli.py                #   terminal chat: the first client of the event stream
│   │   └── tools/                #   what the model can call; the employee always comes from the session
│   │       ├── base.py           #     DirectTool (runs at once) / ConfirmedTool (propose, then execute)
│   │       ├── policies.py       #     search_policies
│   │       ├── plan.py           #     get_my_plan, complete_task
│   │       ├── hr.py             #     get_leave_balance, update_my_details (schema built from config)
│   │       ├── escalate.py       #     escalate (email, with HR's manual-contact fallback)
│   │       ├── service_desk.py   #     raise_service_request (schema from the catalogue), get_my_requests
│   │       └── catalog.py        #     the tools offered, built from config
│   ├── onboarding/               # [4] onboarding engine
│   │   ├── plan.py               #   pure logic: build a plan, blocked, complete/skip, handoffs, reschedule
│   │   ├── due.py                #   due status (upcoming / due today / overdue) in the company timezone
│   │   ├── store.py              #   MongoDB: plans + events in one transaction, version check
│   │   ├── view.py               #   a plan as read: + blocked, waiting on, due status
│   │   ├── service.py            #   create / get (refresh) / complete / skip; HR + ticketing via adapters
│   │   └── cli.py                #   create / show / complete / skip / events / list
│   ├── policies/                 # [3] policy ingestion and search
│   │   ├── parsing.py            #   PDF/DOCX/Markdown → sections (heading path + text, or page)
│   │   ├── chunking.py           #   sections → passages within a length cap, never across sections
│   │   ├── audience.py           #   applies_to → stored audience (None = everyone) + search filter
│   │   ├── store.py              #   MongoDB: documents, chunks, vector index, atomic replace
│   │   ├── ingest.py             #   validate → parse → chunk → embed → store
│   │   ├── search.py             #   search_policies(question, employee) → cited passages
│   │   └── cli.py                #   ingest / search / list / delete from the command line
│   ├── accounts/                 # sign-in (MVP plan in TODO.md; invites and the API come next)
│   │   ├── passwords.py          #   password rules + scrypt hashing
│   │   └── store.py              #   MongoDB: accounts; one per email and per employee
│   ├── storage/mongo.py          # MongoDB connection from MONGODB_URI / MONGODB_DB
│   ├── config_loader.py          # YAML → models, cross-file checks, env-var credentials
│   ├── utils/speech.py           # speakable text (lists, field names, dates); used by adapters and the agent
│   ├── check_config.py           # CLI: validate config/ files
│   └── adapters/                 # [2] adapter layer
│       ├── base.py               #   ActionResult, AdapterError, NotConnectedError
│       ├── interfaces/           #   HRProvider, TicketingProvider, LLMProvider, EmbeddingProvider, Email/Calendar
│       ├── providers/            #   real implementations, one per external system
│       │   ├── frappe_hr.py      #     Frappe HR (REST /api/resource/...)
│       │   ├── yaml_hr.py        #     employees from a YAML file (demo / local development; writes in memory)
│       │   ├── file_ticketing.py #     service desk in a JSON file (demo; locked, atomic writes)
│       │   ├── anthropic_llm.py  #     Claude
│       │   └── ollama_embeddings.py #  Ollama embeddings (address from OLLAMA_URL)
│       ├── not_connected.py      #   "I wanted to do X, but I don't have access to Y yet"
│       ├── wrappers/             #   same interface, adds behaviour on top of any adapter
│       │   └── coercing_hr.py    #     custom fields → declared types, for every HR system
│       └── registry.py           #   config → concrete adapters, wrappers applied
├── scripts/                      # demo tooling, not part of the product
│   ├── demo_reset.sh             #   wipe local MongoDB + demo tickets, bring it back up, re-ingest policies
│   └── demo_desk.py              #   play IT: list / show / resolve tickets in the file-backed desk
├── docs/demo.md                  # how to run the demo for an audience
├── docs/towards-a-personal-assistant.md # exploration: agenda, authority ladder, learning by watching
├── seed/policies/                # demo policies (Markdown) + policies.yaml manifest with audiences
├── seed/showcase/                # a Word policy HR uploads live in the demo (not loaded by the reset)
├── seed/employees.yaml           # demo employees for the YAML HR adapter (the demo's HR system)
├── docker-compose.yml            # local MongoDB (atlas-local, pinned); component 13 adds the rest
└── tests/                        # test_integration_*.py are opt-in (pytest -m integration)
```

Later phases add `api/`, `web/` and `eval/`.

## Key design decisions (components 1–2)

| Decision | Why |
|---|---|
| **One `Conditions` model** used by both blueprint tasks and policy `applies_to` | Task filtering and policy filtering are the same question ("does this apply to this employee?"). One implementation, one set of tests. Empty list = no restriction. |
| **Conditions are an open attribute → values map** (`{location: [London], department: [Engineering]}`), not fixed fields | Which dimensions matter is the company's call. Keys can be a standard attribute (`role`, `location`, `employment_type`) or any string custom field from `company.yaml`; `load_config` checks keys and `allowed_values` across files so typos fail at load time. An employee with no value for a key doesn't match, so restricted content is never applied by accident. |
| **Blueprint is validated as a graph** (unique ids, known dependencies, no cycles, no task due before a task it depends on, `agent_does` needs a known connector action, `human_handles` needs an `owner`, deadline syntax `start±Nd/w`) | Mistakes must fail when HR saves the blueprint, with a readable message, not mid-onboarding for a real new hire. |
| **A dependency on a task that doesn't apply to the employee counts as done** (decided for component 4) | E.g. a task depending on London-only `right-to-work-uk` must not block an Austin hire forever. |
| **Persona limits are enforced twice**: `validate_overrides` when a user saves, `resolve_persona` every time the agent runs | Saving gives the user clear errors; resolving re-checks because HR may tighten limits later, and a now-disallowed choice should quietly fall back to the baseline, not break the agent. Avatars are picked by id from a company catalog of local images, so no user-supplied URL makes clients call outside servers. |
| **No versioning in v1** (blueprint or policies) | POC scope. Editing the blueprint changes it in place; re-uploading a policy replaces it. `effective_date` stays as citation metadata only. Revisit if in-flight plans or future-dated policies need protecting. |
| **`__data_owner__` on every persisted model** | Makes the privacy split (principle 5) explicit in the type itself, so the future repository layer can refuse to serve user-owned data to HR roles generically instead of per-endpoint. |
| **Config holds env-var names, not secrets** (`credentials_env: {api_key: FRAPPE_API_KEY}`), and the names are validated as `UPPER_SNAKE` | Admin-editable YAML is never a secret store; pasting a real key into it fails validation. |
| **Reads return models / raise; writes return `ActionResult`** | A failed or not-connected write is something the agent should *explain* to the user ("I couldn't update your address because…"), so it's data. A failed read is usually a bug or outage, so it's an exception. |
| **Field mapping lives in Frappe adapter settings**, not code | Every Frappe install names things differently (`branch` vs a custom `location` field). HR can remap in config; the agent only sees canonical `Employee` fields. |
| **Writable HR fields are an allowlist** (`writable_fields`) | The agent can update a t-shirt size, never a salary, unless HR explicitly allows it. |
| **LLM interface = one streamed model turn**, the loop lives in the agent core | The confirmation gate, logging and tool dispatch are ours, provider-independent. The adapter only translates messages and streams `TextDelta` → `ToolCallRequested` → `TurnComplete`. |
| **`ChatMessage.provider_raw`** | Claude returns thinking blocks that must be sent back unchanged on the next request. The neutral message keeps the provider's raw content opaquely so replay is exact without leaking Anthropic types into the agent. |
| **Layered system prompt as `SystemSegment`s with a `cacheable` flag** | Stable layers (safety, company rules, persona) come first and get prompt-cached; volatile layers (onboarding state, memory) come after. |
| **Claude defaults**: `claude-opus-5-5`, effort `medium`, server-side refusal fallback on | Effort is the cost/quality knob (medium suits HR chat). Fallback means a rare safety-classifier decline is retried on another model instead of failing; turn off with `llm.refusal_fallback: false`. Tool-input streaming is left off: our tool inputs are tiny and we only act on complete, server-validated inputs. |
| **Chat transport: SSE** (+ REST POST for confirmations) | Chat is server→client streaming; SSE is plain HTTP, proxy-friendly, auto-reconnects, and trivial for a future voice client. WebSockets' bidirectionality isn't needed because confirmations are discrete REST calls. |

## Key design decisions (component 3: policy ingestion and search)

| Decision | Why |
|---|---|
| **Embeddings via Ollama behind `EmbeddingProvider`**, `qwen3-embedding:4b`, 1024-length vectors | Runs on the company's hardware (principle 2) without PyTorch in our app; a plain async HTTP adapter like Frappe's; the same service can later host a self-hosted LLM. The model is config, so a CPU-only company can use `0.6b`. |
| **Separate `embed_documents` / `embed_query`**, prefixes in config | Many embedding models need queries and passages marked differently; that's the adapter's business, so callers just say which they have. Prefixes keep their exact whitespace. |
| **`truncate: false`** on every embedding request | Ollama's default silently embeds only the start of an over-long passage. We'd rather fail loudly; the chunker keeps passages far under the limit anyway. |
| **Chunks follow headings**, capped at `max_chunk_chars`; title + heading path embedded in front | A chunk never spans two sections, so its citation is always exact. "Carry over up to 5 days" alone doesn't say *what*; "UK Annual Leave Policy > Carrying over" does. PDFs have no reliable headings, so they cite the page. |
| **Audience stored per attribute, `null` = everyone; filter is "my value OR null"** | MongoDB's vector-search filters can't match an empty list or a missing field (checked against atlas-local), so "no restriction" must be stored explicitly. The filter runs *inside* the vector search, so restricted text never reaches the agent and filtering can't empty the top results. HR still writes `applies_to` exactly like blueprint conditions. |
| **Index built from config; missing audience fields backfilled at startup** | Filterable attributes include company custom fields. Adding one would otherwise hide every older policy (a missing field matches nothing). |
| **Chunks record their embedding model; search filters on it** | Vectors from different models aren't comparable. After a model change, old chunks are ignored until re-ingested instead of returning nonsense. |
| **Re-upload swaps chunks in one transaction** (30s limit) | Search results are read back from the collection, so old and new passages are never returned together. The limit stops pymongo retrying for 120s when MongoDB is down. |
| **Store refuses to search until `ensure_ready` has run** | `$vectorSearch` on a missing index returns no results, not an error, which the agent would turn into a confident "I don't know". |
| **Search is a function, not an endpoint** | The agent calls it as a tool with the employee from the signed-in session; an HR "preview as employee" may come with the admin console. Outages raise rather than returning `[]`, so they can't look like "no policy covers this". |
| **MongoDB and Ollama addresses from env vars** (`MONGODB_URI`, `OLLAMA_URL`) | They differ between a laptop and Docker Compose while company config doesn't. Defaults match local development. |

## Key design decisions (component 4: onboarding engine)

| Decision | Why |
|---|---|
| **Plans are created explicitly** (`create_plan(employee_id)`, a CLI now, the admin console later); one plan per employee | Tasks like `laptop-setup` are due before the start date, so the plan must exist before the new hire ever talks to the agent. The plan's MongoDB `_id` is the `employee_id`, so a second plan is refused. |
| **A plan copies its tasks from the blueprint** (title, mode, owner, connector action, real due date); tasks that don't apply are left out and dependencies on them count as done | Blueprints aren't versioned, so a link would let an HR edit change a plan mid-onboarding. Re-syncing plans with blueprint edits is a future improvement (TODO.md). |
| **Three statuses: `todo`, `done`, `skipped`** (a checklist, not a project tracker), plus an optional `problem` text for HR; `blocked` is calculated from dependencies, never stored | An unfinished `human_handles` task is always waiting on its owner, and `handoff` says whether a ticket exists, so "waiting" needs no status. A failed connector action is told to the user straight away; a failed handoff is the only failure HR must see, and it's a `problem`. A stored "blocked" could go stale. |
| **Who completes what:** the agent marks `agent_does` done after the connector succeeds; the employee marks their `agent_guides` and `human_handles` tasks done; the system marks a task done when its ticket is resolved; HR can do anything, including skip. Every change records who made it (`Actor`) and when | The people doing `human_handles` work don't use the app in v1, so completion has to come from their system, the new hire or HR. The record lets HR see how each task got done. |
| **Connector actions by mode:** `agent_does` is run by the agent in conversation after the user confirms; a `human_handles` handoff (e.g. a ticket) is opened by the engine itself as soon as the task can start; a failed or not-connected handoff is recorded as a `problem` HR can see | Handoffs often fall before day one, when there's no user to confirm, and they're the company asking its own staff, not the agent acting for the employee. |
| **HR sync is one-way and start date only:** a moved start date recalculates due dates of unfinished tasks. No mirroring into Frappe's Employee Onboarding | Keeps `HRProvider` unchanged. Re-filtering on location/role changes and mirroring are future improvements (TODO.md). |
| **Due status is calculated, reminders are deferred:** upcoming / due today / overdue, worked out from today's date whenever the plan is loaded | Nothing to schedule and nothing to go stale. Proactive reminders are a future improvement (TODO.md). |
| **Events are written in the same transaction as the status change** (org-owned `events` collection, fixed catalog of event types); XP is calculated from them, not awarded by subscribers | No bus, no "award once" logic, nothing lost on a crash, and changed XP rules apply to past events automatically. |
| **One document per plan, tasks inside; a `version` number guards against lost updates; conflicts retried automatically (up to 3 tries)** | Plans are small and always used whole. A write only succeeds if the version is still the one that was read, so two simultaneous changes can't overwrite each other. A retry re-reads the plan and re-checks the change; if it no longer makes sense ("already done by HR") that's the result, not an error. |
| **`Ticket` gets `resolved: bool`** | Every service desk names its states differently ("Done", "Resolved", "Closed"). The adapter translates; the engine only asks "has IT finished this?". |
| **`yaml_hr` provider for the demo** (`seed/employees.yaml`, re-read on every call; writes kept in memory) | Frappe hasn't been run live. A file-backed HR adapter makes the engine demo-able offline; swapping to Frappe (cloud or self-hosted) is a config change. Writes in memory so the app never rewrites a git-tracked seed file. |
| **`get_plan` refreshes first:** moved start date, resolved tickets, handoffs not yet opened. If HR or ticketing is down, the refresh is skipped with a warning and the stored plan is returned | No scheduler needed, and no caller can forget to refresh. An outage never hides a plan, it only leaves it slightly behind. Creating a plan still fails loudly without HR. |
| **Duplicate ticket after a crash: accepted for the POC** | The ticket and the plan can't share a transaction. The window is tiny and the worst case is IT closing a duplicate. Fixes logged in TODO.md. |

## Key design decisions (component 5: agent core)

| Decision | Why |
|---|---|
| **A turn yields a stream of typed events** (`text`, `citation`, `confirmation_request`, `action_result`, `turn_end`); the core never prints or sends | The client is the swappable part: the CLI prints events, the chat API turns them into SSE, a voice client would speak them, with no change to the core. A stream (rather than an output interface the core calls) lets a confirmation simply end the turn; the answer arrives as the next call, which fits HTTP. Every turn ends with exactly one `turn_end`. |
| **Citations: the model writes `[P1]` markers, the core strips them and emits `citation` events** | Works with any LLM provider, places each citation right after the claim it supports, and keeps the text speakable. The core can also notice a policy answer that cites nothing. Anthropic's built-in citations would tie us to one provider. |
| **A pending confirmation is saved with the conversation (MongoDB)** | Survives restarts and page reloads, and works with more than one app instance. Answering needs the confirmation's id (a repeated click can't run an action twice); a new message instead of an answer counts as "no"; the action is re-checked against current data before it runs. |
| **Action log: org-owned, writes only, field names but no values, no conversation text** | HR can audit what the agent changed and that the employee agreed (declined proposals are logged too), without learning what the employee asks about. Values stay in the HR system under its own access control. |
| **Escalation is an email, sent only after the employee confirms; if it can't be sent, the agent gives HR's `escalation.manual_contact` text** | Sending a question to HR shares it outside the conversation, so the employee approves the exact email. Email is a stub in v1, so for now the fallback always applies; HR edits it in config, and a default is built from the contact's name and email. |
| **System prompt = platform rules → company rules → persona, nothing that changes mid-conversation; today's date and plan progress go in a per-turn context note** | Persona last, so it can't override rules (principle 6). Caching matches an identical start, so a changing line in the system prompt would miss the cache on every call. Only the platform and company layers are marked cacheable, so all employees share that cache entry. |
| **Tools run in-process, not through MCP servers** (each tool: name, JSON input schema, Pydantic input model, read/write flag) | MCP would add a dependency, extra processes and a harder problem: getting the signed-in employee's id to a separate server without the model being able to influence it. Nothing outside the app calls our tools in v1. The shapes match MCP's, so a thin MCP layer can expose them later without a rewrite (TODO.md). |
| **Two kinds of tool: direct (runs at once) and confirmed (`propose` describes the change, `execute` runs it after the employee accepts and checks everything again)** | The employee may answer much later; by then HR may have finished the task. `propose` never changes anything, so a declined or abandoned confirmation leaves no trace except its action-log entry. |
| **One tool per connector action, with an optional task link: `update_my_details(values, task_id?)`** | Its input schema is built from config (only the HR adapter's `writable_fields`, typed from the company's custom fields, e.g. T-shirt size XS–XXL), so the model knows exactly what it can set and a new writable field needs no code. With `task_id` it also finishes that `agent_does` task, only after HR accepted the change and only if every field the task asks for was given. A generic `do_task` couldn't tell the model which values a task needs. `HRProvider` gained a `writable_fields` property for this. |
| **Each tool decides whether it's offered (`Tool.from_setup(setup) -> tool or None`); `catalog.py` only lists them** | The rule "only offer `update_my_details` if something is writable" belongs with that tool, not in a growing chain of `if`s. Setup arrives as one `ToolSetup` object, so a tool needing new config adds a field, not a parameter on every caller. The list is written by hand (no auto-registration), so one file shows everything the model can do; a test fails if a tool class is missing from it. |
| **`complete_task` needs no confirmation** | It records the employee's own "I've done it", is announced straight away, and only covers tasks the employee may tick off; the plan logic refuses the rest. A confirmation on every "done" would slow down the main onboarding flow. |
| **`search_policies` shows passages and references, never scores; an outage is an error, not "no results"** | Scores don't separate relevant from irrelevant (component 3), so the model must judge the text. "I couldn't search" and "no policy covers this" lead to different answers. |
| **The per-turn context note is the first part of the employee's message, stored in the history as sent** | Our `ChatMessage` has no system role, and storing exactly what was sent keeps every call's start identical (caching). Old notes stay in the history; the newest one wins ("it replaces any earlier version"). The transcript shown to the employee leaves them out. |
| **A failed or cut-off answer is left out of the history; the next message joins the unanswered one** | The model mustn't build on half an answer. Joining keeps user and assistant turns alternating, which providers expect. Tool calls that already ran stay in the history with their results, so nothing is done twice. |
| **One confirmation per model turn; every tool result of that turn waits and goes back together** | The model must get all results of a turn in one message. A second write in the same turn gets "one change at a time", so the employee is never asked two things at once. |
| **No answer without the employee's HR record** (HR down → "try again shortly") | Policy search filters by the employee's attributes and every tool acts on their record; guessing would risk showing policies meant for someone else. |
| **At most 8 model calls per turn** | A confused model can't loop (and spend) forever; the employee is asked to split the question. |
| **Conversations: one MongoDB document each, version-checked; every read takes the employee id** | Privacy is enforced by the data layer: there's no method that reads another employee's conversations. The version check stops two tabs overwriting each other. |
| **Employee-written text (personality notes, a renamed agent's name) is quoted as a JSON string** | Escaped quotes and newlines mean it can't break out and pose as a rule. |

### Service desk requests

| Decision | Why |
|---|---|
| **One tool, `raise_service_request`, for every kind of request; the kinds live in `config/service_desk.yaml`** | Software access, a hardware fault and a building pass are the same action: a ticket in the service desk. A tool per kind would mean code for every new kind. Its own file because the service desk team owns it, not HR. |
| **Each request type names one specific thing from a fixed list** (the application, the security group, the hardware problem); free text only goes in the details | Tickets arrive in a shape IT already triages, and the agent can't raise tickets about anything else. The input schema is built from the file, so a name outside it fails before the employee is asked. Conditions (same as blueprint tasks) limit a type or one option to some employees; a refusal names what they *can* request. |
| **Not part of the onboarding plan** | A request is raised whenever the employee asks for one. It doesn't add, finish or change a task. |
| **`get_my_requests` asks the service desk, by the employee's work email** | Only the desk knows whether a ticket is still open, so we keep no copy that could go stale. It also shows handoffs opened for the employee (the laptop). `TicketingProvider` gained `list_tickets_for(requester_email)`, and `Ticket` gained `created_at`. Without a work email the agent neither raises nor lists tickets. |
| **Confirmed like `escalate`; the action log records the desk as recipient, never the details** | The ticket shares what the employee wrote outside the conversation, so they approve the exact ticket. HR sees that a request was raised, not what it was about. |

### Accounts (sign-in)

| Decision | Why |
|---|---|
| **An account is separate from the employee record and stores the `employee_id`** | The HR system owns the employee; we own the account. Emails change, so the link can't depend on them. An HR user may have no employee record. |
| **The password hash isn't a field of `Account`; only `find_for_sign_in` returns it** | HR will see lists of accounts. What isn't in the model can't leak into a response or a log. |
| **Built-in `scrypt`, about 16 MB per hash, at most two at once** | No extra package, and it fits the 1 GiB server. Each hash records its cost, so it can be raised later without locking anyone out. |
| **An unknown email does the same hashing work as a wrong password** | Otherwise the response time would reveal who has an account. |

## Build plan

Where this could go beyond onboarding (exploration, not planned): [docs/towards-a-personal-assistant.md](docs/towards-a-personal-assistant.md).

1. ✅ Core models and validation
2. ✅ Adapter layer (HR/Ticketing/LLM interfaces, Frappe HR, Anthropic, email/calendar/ticketing stubs)
3. ✅ Policy ingestion and search (PDF/DOCX/MD → chunk → embed → MongoDB vector search)
4. ✅ Onboarding engine (plan instantiation, state, HR sync, due status, domain events; reminders deferred, see TODO.md)
5. ✅ Agent core (tool loop, prompt assembly, confirmations, action log, conversation storage, CLI chat)
   - Policy answers: the agent judges whether the retrieved passages actually answer the question (no score cut-off: relevant and irrelevant passages score in the same range). If they look weak, it searches again with rephrased wording ("holiday" → "paid leave / time off") before saying "I don't know" and escalating. Found in component 3: the same question ranked the right passage 1st or 4th depending on wording.
6. Initiative: the agent speaks first (design parked 2026-12-09, not started)
   - Use cases, with what each one waits on: [docs/initiative.md](docs/initiative.md).
   - Why: the agent already perceives (connectors, policy search), acts (tools + confirmations) and will remember (component 10). Initiative is the missing primitive between a chatbot you visit and an assistant that works for you.
   - Pipeline: **trigger → decide → speak → deliver.**
     - *Triggers* produce a signal (employee, kind, de-duplication key, facts) from stored domain events (polled from a saved position, no message broker) or time (task due soon, HR date fields such as visa expiry).
     - *Decide*: rules decide whether to speak, the LLM only decides how. The rules are typed trigger kinds in config (`extra="forbid"`), with each delivered key recorded and a cooldown so nothing repeats.
     - *Speak*: the runner adds a "from the system, not the employee" note as a user-side message (the existing context-note mechanism), and the agent runs its normal tool loop. It may propose changes, never make them without confirmation.
     - *Deliver*: start **pull-based**. When a conversation opens, the agent catches the employee up on what changed since their last visit. No scheduler, push channel or chat API needed. Push (unread messages, email) comes later and needs the chat API and a scheduler.
   - Open questions: who owns the delivery log (user or org data); whether the employee can mute initiative (a user-owned preference, ties in with component 10).
7. Chat API (SSE typed events)
8. Employee web app (PWA)
9. HR admin console
10. Persona + user memory
11. Jira adapter
12. Progression
13. Docker Compose packaging
14. Evaluation set (15–20 HR questions, incl. escalations)

## Open questions for review

1. ~~**Embeddings (needed for component 3).**~~ **Decided:** Ollama behind an `EmbeddingProvider` interface, default model `qwen3-embedding:4b` (configurable; `0.6b` for CPU-only servers). Chosen over `sentence-transformers` to avoid PyTorch, to keep the adapter a plain async HTTP adapter, and because the same service can later serve a self-hosted LLM.
2. **Frappe HR hasn't been run live.** The demo uses the YAML HR adapter (`seed/employees.yaml`) until it is; the Frappe settings stay in `company.yaml`, commented out. MongoDB vector search is now verified against `mongodb-atlas-local` (integration tests). The Frappe adapter is still only tested against mocked HTTP responses shaped like Frappe's documented `/api/resource` and `/api/method` APIs; the leave-balance method name (`hrms...get_leave_details`) in particular needs a live check.
3. ~~**HR sync for onboarding tasks** (component 4).~~ **Decided:** no mirroring into Frappe's "Employee Onboarding" doctype in v1; HR sees progress in our admin console, and `HRProvider` needs no new methods. Sync is one-way: a moved start date in the HR system recalculates due dates. Mirroring is logged in TODO.md as a future improvement.
