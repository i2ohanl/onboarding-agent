# Personal Onboarding Agent (v1)

A personal AI agent that a company runs on its own infrastructure. Every employee gets their own agent; in v1 it onboards new hires and answers HR questions with cited policies.

> Status: **Phase 1** — core models (component 1) and the adapter layer (component 2) are implemented with tests. Everything else below is the plan.

## Quick start (Phase 1)

```bash
cp .env.example .env   # fill in keys (only needed from component 5 on)
uv sync
uv run pytest
uv run python -m onboarding_agent.check_config   # validate config/company.yaml + config/blueprint.yaml
```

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
        TOOLS["MCP tool servers<br/>(standard tool names)"]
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

**How a request flows:** the client opens an SSE stream → the agent core assembles the system prompt from layered sources → calls the `LLMProvider` → when the model asks for a tool, the core runs it through an MCP tool server. Read tools run immediately; write tools first emit a `confirmation_request` event and wait for the user's accept/reject. Tools talk only to adapter interfaces, so swapping Frappe for another HR system means writing one new adapter.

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
│   └── blueprint.yaml            #   onboarding blueprint (11 tasks, all three modes)
├── src/onboarding_agent/
│   ├── models/                   # [1] Pydantic domain + config models
│   │   ├── common.py             #   DataOwner, StrictModel, Conditions (shared audience filter)
│   │   ├── attributes.py         #   attribute vocabulary: standard + custom field defs, condition checks
│   │   ├── employee.py           #   Employee + custom-field value coercion/validation
│   │   ├── blueprint.py          #   Blueprint/tasks + graph & deadline validation
│   │   ├── policy.py             #   PolicyDocument (re-upload replaces; no versions in v1)
│   │   ├── persona.py            #   Persona, limits, user overrides → effective persona
│   │   ├── memory.py             #   User memory (user-owned)
│   │   ├── progression.py        #   XP rules and levels (config)
│   │   └── company.py            #   CompanyConfig, LLM + connector config
│   ├── config_loader.py          # YAML → models, cross-file checks, env-var credentials
│   ├── check_config.py           # CLI: validate config/ files
│   └── adapters/                 # [2] adapter layer
│       ├── base.py               #   ActionResult, AdapterError, NotConnectedError
│       ├── interfaces/           #   HRProvider, TicketingProvider, LLMProvider, Email/Calendar
│       ├── providers/            #   real implementations, one per external system
│       │   ├── frappe_hr.py      #     Frappe HR (REST /api/resource/...)
│       │   └── anthropic_llm.py  #     Claude
│       ├── not_connected.py      #   "I wanted to do X, but I don't have access to Y yet"
│       ├── wrappers/             #   same interface, adds behaviour on top of any adapter
│       │   └── coercing_hr.py    #     custom fields → declared types, for every HR system
│       └── registry.py           #   config → concrete adapters, wrappers applied
└── tests/
```

Later phases add `ingestion/`, `engine/`, `agent/`, `api/`, `mcp_servers/`, `web/`, `seed/`, `eval/` and `docker-compose.yml`.

## Key design decisions (Phase 1)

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
| **LLM interface = one streamed model turn**, the loop lives in the agent core | The confirmation gate, logging and MCP tool dispatch are ours, provider-independent. The adapter only translates messages and streams `TextDelta` → `ToolCallRequested` → `TurnComplete`. |
| **`ChatMessage.provider_raw`** | Claude returns thinking blocks that must be sent back unchanged on the next request. The neutral message keeps the provider's raw content opaquely so replay is exact without leaking Anthropic types into the agent. |
| **Layered system prompt as `SystemSegment`s with a `cacheable` flag** | Stable layers (safety, company rules, persona) come first and get prompt-cached; volatile layers (onboarding state, memory) come after. |
| **Claude defaults**: `claude-opus-5-5`, effort `medium`, server-side refusal fallback on | Effort is the cost/quality knob (medium suits HR chat). Fallback means a rare safety-classifier decline is retried on another model instead of failing; turn off with `llm.refusal_fallback: false`. Tool-input streaming is left off: our tool inputs are tiny and we only act on complete, server-validated inputs. |
| **Chat transport: SSE** (+ REST POST for confirmations) | Chat is server→client streaming; SSE is plain HTTP, proxy-friendly, auto-reconnects, and trivial for a future voice client. WebSockets' bidirectionality isn't needed because confirmations are discrete REST calls. |

## Build plan

1. ✅ Core models and validation
2. ✅ Adapter layer (HR/Ticketing/LLM interfaces, Frappe HR, Anthropic, email/calendar/ticketing stubs)
3. Policy ingestion (PDF/DOCX/MD → chunk → embed → MongoDB vector search)
4. Onboarding engine (plan instantiation, state, HR sync, deadline nudges, domain events)
5. Agent core (tool loop, prompt assembly, confirmations, action log)
6. Chat API (SSE typed events)
7. Employee web app (PWA)
8. HR admin console
9. Persona + user memory
10. Jira adapter
11. Progression
12. Docker Compose packaging
13. Evaluation set (15–20 HR questions, incl. escalations)

## Open questions for review

1. ~~**Embeddings (needed for component 3).**~~ **Decided:** Ollama behind an `EmbeddingProvider` interface, default model `qwen3-embedding:4b` (configurable; `0.6b` for CPU-only servers). Chosen over `sentence-transformers` to avoid PyTorch, to keep the adapter a plain async HTTP adapter, and because the same service can later serve a self-hosted LLM.
2. **Docker isn't installed on this machine**, so the `mongodb-atlas-local` vector-search check and the Frappe HR adapter against a live instance are not verified yet. The Frappe adapter is tested against mocked HTTP responses shaped like Frappe's documented `/api/resource` and `/api/method` APIs; the leave-balance method name (`hrms...get_leave_details`) in particular needs a live check.
3. **HR sync for onboarding tasks** (component 4) — Frappe's "Employee Onboarding" doctype has its own activity list. Do we mirror our plan into it (HR sees progress in Frappe) or keep progress only in our admin console? This decides the extra `HRProvider` methods.
