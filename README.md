# Personal Onboarding Agent (v1)

A personal AI agent that a company runs on its own infrastructure. Every employee gets their own agent; in v1 it onboards new hires and answers HR questions with cited policies.

> Status: components 1–5 (models, adapters, policy search, onboarding engine, agent core) are done. A web app covers sign-in, HR's onboarding plans and the employee chat; the rest still runs from the command line. See the [build plan](docs/build-plan.md).

## What runs where

The current set-up is a development set-up on one machine. The Python code runs directly on your computer and talks to three other systems:

```mermaid
flowchart LR
    subgraph Machine["Your computer"]
        CLI["Python web app and command-line tools<br/>(run with uv)"]
        FILES[("Files<br/>config/ · seed/ · var/")]
        OLLAMA["Ollama, installed natively<br/>localhost:11434"]
        subgraph Docker["Docker"]
            MONGO[("MongoDB + vector search<br/>localhost:27017")]
        end
    end
    CLAUDE["Anthropic API<br/>(internet)"]

    CLI --> FILES
    CLI -->|"text to embed"| OLLAMA
    CLI -->|"policies, plans, chats"| MONGO
    CLI -->|"chat only"| CLAUDE
```

| System | What it does here | How it runs | Set in |
|---|---|---|---|
| **uv + Python 3.12** | Installs the dependencies and runs every command | On your machine | `pyproject.toml`, `uv.lock` |
| **Docker + MongoDB** | Stores policies and their vectors, onboarding plans, conversations and the action log | One container (`mongodb-atlas-local`), started by Docker Compose. Data is kept in Docker volumes. No password, so it only accepts connections from your own machine | `docker-compose.yml` |
| **Ollama** | Turns policies and questions into vectors for search, using `qwen3-embedding:4b` | Installed natively, **not** in Docker: on a Mac, Docker can't use the GPU | `embeddings` in `config/company.yaml` |
| **Anthropic API** | The model that chats (`claude-haiku-5-5`) | Cloud service; needs an API key and is billed by usage | `llm` in `config/company.yaml`, key in `.env` |
| **HR system** (demo) | Employee records | The `employees` collection in MongoDB, starting from `seed/employees.yaml`. A Frappe HR adapter exists but hasn't been run against a live server | `connectors.hr` in `config/company.yaml` |
| **Service desk** (demo) | IT tickets | A local file, `var/demo-tickets.json`, created when first needed | `connectors.ticketing` in `config/company.yaml` |

**What leaves your machine:** only what the chat sends to Anthropic: the conversation, plus the employee, plan and policy details the agent needs to answer. Embedding and storage are local.

## Set it up on your machine

These steps were written for a Mac with Apple Silicon, the only platform this has been run on. Linux should work with the changes noted. On Windows, use WSL2 (untested).

### 1. Install the tools

| Tool | Mac | Linux |
|---|---|---|
| [uv](https://docs.astral.sh/uv/getting-started/installation/) | `brew install uv` | See the link |
| [Docker](https://docs.docker.com/get-started/get-docker/) with Compose | Docker Desktop | Docker Engine with the Compose plugin |
| [Ollama](https://ollama.com/download) | The app, or `brew install ollama` | See the link |

You don't need to install Python: uv downloads 3.12 if you don't have it. Allow about 5 GB of disk space for the MongoDB image (about 2 GB) and the embedding model (about 2.5 GB).

To chat with the agent you also need an Anthropic API key, from the [Claude Console](https://platform.claude.com). Everything else works without one.

### 2. Get the code and check it

```bash
git clone <repository-url> onboarding-agent
cd onboarding-agent
uv sync                                            # creates .venv and installs the dependencies
uv run pytest                                      # unit tests: offline, no Docker, Ollama or key needed
uv run python -m onboarding_agent.check_config     # checks the files in config/
```

Run every command from this folder: the paths in `config/company.yaml` are relative to it.

### 3. Add your API key

```bash
cp .env.example .env
```

Open `.env` and fill in `ANTHROPIC_API_KEY`. Leave the `FRAPPE_` values empty for the demo. Git ignores `.env`; never commit it or put a key in `config/`.

`.env` isn't loaded automatically. Commands that need it are run with `uv run --env-file .env`, as shown below.

### 4. Start MongoDB

Start Docker Desktop, then:

```bash
docker compose up -d --wait                        # returns once MongoDB and its search are ready
```

### 5. Start Ollama and download the embedding model

Open the Ollama app, or run `ollama serve` in a terminal and leave it running. Then:

```bash
ollama pull qwen3-embedding:4b
```

### 6. Load the demo policies and try a search

```bash
uv run python -m onboarding_agent.policies.cli ingest seed/policies/policies.yaml
uv run python -m onboarding_agent.policies.cli search "How much holiday do I get?" --attr location=London --attr employment_type=full_time
```

The search should return passages from the UK annual leave policy. That confirms Python, MongoDB and Ollama are working together.

### 7. Create a plan and chat

Start the web app, and create the first HR account in a second terminal:

```bash
uv run --env-file .env uvicorn onboarding_agent.api.app:app --reload
uv run python -m onboarding_agent.onboarding.cli invite-hr anna@larkspur.example   # prints a one-time code
```

1. As HR: use the code at http://localhost:8000/set-password and sign in. Enter `HR-EMP-00001` (Priya), click **Start onboarding**, then **Generate code** and copy the code.
2. As Priya: in a private window, use that code at the same address and sign in with her work email from `seed/employees.yaml`. You land on the chat.

Ask "How much holiday do I get?". You should get an answer that cites the policy. For a full walkthrough, see [docs/demo.md](docs/demo.md).

### Optional: integration tests

With MongoDB and Ollama running:

```bash
uv run pytest -m integration                       # uses localhost only
```

### Stop or reset

```bash
docker compose down                                # stop MongoDB; your data is kept
./scripts/demo_reset.sh                            # DELETES all local data and tickets, then reloads the demo policies (asks first)
```

### If something doesn't work

| Problem | What to do |
|---|---|
| `couldn't reach Ollama` | Open the Ollama app or run `ollama serve`. |
| Ollama says the model isn't found | Run `ollama pull qwen3-embedding:4b`. |
| MongoDB errors or timeouts | Check that Docker is running and `docker compose ps` shows `healthy`. |
| Port 27017 is already in use | Stop the other MongoDB. Or change the first port in `docker-compose.yml` and set `MONGODB_URI` to match. |
| `missing environment variable(s): ANTHROPIC_API_KEY` | Fill in `.env` and include `--env-file .env` in the command. |

If MongoDB or Ollama is at a different address, set `MONGODB_URI`, `MONGODB_DB` or `OLLAMA_URL`. The defaults are in `.env.example`. If you set them in `.env`, add `--env-file .env` to **every** command.

### Use your own company's data

Change the files, not the code: `config/company.yaml` (connectors, model, rules, persona), `config/blueprint.yaml` (onboarding tasks), `config/service_desk.yaml` (IT requests), `seed/employees.yaml` (employees) and `seed/policies/` (policies, listed in `policies.yaml`). Run `check_config` after editing `config/`, and ingest the policies again after changing them or the embedding model.

## Everyday commands

The web app needs MongoDB and `ANTHROPIC_API_KEY` in `.env`, plus Ollama with the policies ingested for policy answers. Start it, and create the first HR account:

```bash
uv run --env-file .env uvicorn onboarding_agent.api.app:app --reload
uv run python -m onboarding_agent.onboarding.cli invite-hr anna@larkspur.example   # in a second terminal; prints a one-time code
```

Use the code at http://localhost:8000/set-password, then sign in. On the HR page:

- **Add a new hire** creates their employee record and gives them the next free ID. The locations and employment types it offers are `employee_options` in `config/company.yaml`.
- **Generate code** gives a sign-in code for an employee ID: it creates their account, or replaces a forgotten password. Employees land on the chat with their agent.
- **Start onboarding** creates that employee's plan. The onboarding tasks in their chat need it.
- **Onboarding plans** lists every plan. Open one to see its tasks (due, blocked, who handles them, problems), and mark a task done or skip it. Neither can be undone. **History** under the plan shows everything that happened, and who did it.

The demo's employee records live in MongoDB. People in `seed/employees.yaml` are added the first time the app needs a record; after that, editing them in the file changes nothing until you run `scripts/demo_reset.sh`. The service desk is a JSON file (`var/demo-tickets.json`, gitignored): starting onboarding opens the laptop ticket there, and you play IT with the demo desk CLI:

```bash
uv run python scripts/demo_desk.py list                                   # open tickets (--all for resolved too)
uv run python scripts/demo_desk.py resolve DESK-1                         # IT resolves it; opening the plan again marks laptop-setup done
```

You can also chat from the terminal, with the same requirements:

```bash
uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001         # resumes Priya's latest conversation
uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001 --new   # starts a new one
```

Try: "How much holiday do I get?" (a cited answer), "What's on my plan?", "I've met you now, tick that off", "I'm a medium and vegetarian" (a confirmation: answer `y` or `n`), "Does the company pay for my gym?" (no policy: offers to escalate; email is off, so you get the People Team's contact details).

## Architecture

### What's built today

```mermaid
flowchart TB
    HRP["HR page<br/>plans, sign-in codes"]
    CHAT["Chat page<br/>employee chat"]
    PCLI["Policies CLI<br/>ingest, search"]

    ENGINE["Onboarding engine<br/>plan · handoffs"]
    CORE["Agent core<br/>tool loop · prompt · tools"]
    POLICY["Policy search<br/>ingest · embed · cite"]

    subgraph Adapters["Adapters"]
        TKT["Ticketing<br/>desk file"]
        HR["HR<br/>mongodb, yaml, frappe"]
        LLM["LLM<br/>Anthropic"]
        EMB["Embeddings<br/>Ollama"]
    end

    subgraph Mongo["MongoDB"]
        ORG[("Org-owned<br/>plans · events · action log<br/>policies · chunks")]
        USR[("User-owned<br/>conversations")]
    end

    HRP --> ENGINE
    CHAT --> CORE
    PCLI --> POLICY
    CORE --> ENGINE
    CORE --> POLICY

    ENGINE --> TKT
    ENGINE --> HR
    ENGINE --> ORG
    CORE --> TKT
    CORE --> HR
    CORE --> LLM
    CORE --> USR
    CORE --> ORG
    POLICY --> EMB
    POLICY --> ORG
```

The engine and the agent core each call the HR and ticketing adapters directly. The agent core reaches plans and policies only through the engine and policy search. Email is left out because it's switched off in the demo.

### Target design for v1

Sign-in, HR's onboarding plans and the chat are built; the rest of the web clients, progression and Jira aren't yet.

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

## More documentation

- [docs/design.md](docs/design.md): the folder-by-folder layout and the reasons behind the main design choices.
- [docs/build-plan.md](docs/build-plan.md): what's built, what comes next, and open questions.
- [docs/demo.md](docs/demo.md): how to run the demo for an audience.
