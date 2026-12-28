# TODO — deferred decisions

Unplanned things found while reviewing the code, which we chose not to handle yet.
Planned work belongs in docs/build-plan.md, not here. The one exception is the MVP plan below.

Each item: what it is, where it was found, status, and when it starts to matter.

## MVP plan: portals and deployment

Agreed direction from 2026-12-28. Kept here on request, although it is planned work.
Goal: replace the terminal commands with web interfaces, running online.

### Decided

- **Embeddings: Azure OpenAI, `text-embedding-3-small`, 1024 dimensions, instead of Ollama in the deployed app.**
  Why: we'd rather use a free, low-compute VM and pay per API call than pay for a VM big enough to run a model.
  Ollama stays as an option for companies that won't send policy text outside.
  Consequence: policy text and every search query go to Azure OpenAI. Check its data retention terms before using real company data.
- **Hosting: one free-tier Azure VM.** The free sizes (B1s, B2ats v2, B2pts v2) have 1 GiB of memory; 750 hours a month covers one VM running all the time.
- **Docker Compose, not Kubernetes.** Kubernetes mainly helps across several machines; on one it only adds work.
- **Database: MongoDB Atlas free tier for the deployed app** (512 MB storage, 3 search indexes; we use 1).
  Why: `mongodb-atlas-local` (database plus search process) isn't expected to fit in the free VM's 1 GiB next to the app, and a VM with about 8 GB costs roughly $62 a month.
  `MONGODB_URI` already makes the address configurable; local development keeps `mongodb-atlas-local`.
  Consequence: all app data, including conversations, sits in MongoDB's cloud. Fine for fictional demo data; a real company would run its own (principle 2).
- **Sign-in: our own accounts and one-time codes first, Microsoft sign-in before any real customer.**
  Why: a buyer will expect Microsoft, but new hires may need the app before IT creates their work account, so invites are useful either way, and most of the work is shared.
  - People sign in with their work email. The account stores the link to their employee id, because emails can change.
  - HR generates a one-time code for an employee on the HR page (expires after 72 hours); the person sets a password with it at `/set-password`. A forgotten password means a new code. HR accounts come from the `invite-hr` command on the server.
  - Two roles, `employee` and `hr`. HR never sees conversations, whatever their role.
  - Kept minimal on purpose (2026-12-29): who's signed in is held in memory, with no time limit, so a server restart signs everyone out.
  - Chat and the HR portal are one server at one address (`/chat`, `/hr`) with one sign-in. The service desk is a separate server.
  - Passwords are hashed with Python's built-in `scrypt`, at a setting using about 16 MB per sign-in (the VM has 1 GiB). A wrong password and an unknown email get the same error message.

### Needs a decision

- **Giving one person both roles.** An account can hold both, but nothing sets that up yet: inviting someone who already has an account is refused. Matters from: HR portal, if the demo's HR user should also have a chat.
- **New dependencies to approve:** `python-multipart` (policy uploads). The web pages are plain HTML, so no React.
- **Domain name.** Needed for HTTPS: one address for the main app, one for the service desk.

### Step 1: Rounding off the edges

One unit at a time, with a review after each.

1. [x] **API base and sign-in**, in three units:
   - [x] accounts: model, password hashing, MongoDB storage (built 2026-12-28);
   - [x] invites: one-time codes, and the command for the first HR account (built 2026-12-29);
   - [x] sign-in: FastAPI server, login and set-password pages, sign out, role checks (built 2026-12-29). The employee id always comes from the session.
2. [x] **Chat API** (built 2026-12-29): stream the existing typed events (SSE). A turn finishes and saves even if the browser closes; one turn at a time per conversation.
3. [x] **Chat page** (built 2026-12-29), plain HTML: streaming answers, citations, confirm/decline cards.
4. [x] **Onboarding plans on the HR page** (built 2026-12-29): start an employee's onboarding, view their plan and its history, mark tasks done or skip them.
   The commands it replaces are gone from `onboarding.cli`; only `invite-hr` stays. No route to conversations.
5. [ ] **Finish the chat page (next):** keep sources on old answers after a reload (today they disappear), add the "my plan" panel, then remove the terminal chat (`agent.cli`).
6. [x] **Employee records** (built 2026-12-29, before step 5), in two units:
   - [x] a MongoDB HR adapter, seeded from `seed/employees.yaml`, so updates survive a restart;
   - [x] a form on the HR page to add a hire. The app picks the employee ID.
   Not covered: editing or removing someone, seeing a list of employees, and leave balances for new hires (they have none).
7. [ ] **Policy upload on the HR page** (replaces `policies.cli`).
8. [ ] **Service desk page** (replaces `scripts/demo_desk.py`): a small separate app outside `src/`, sharing the ticket file, with its own login.
9. [ ] **Full walkthrough:** the `docs/demo.md` script done entirely in browsers.

### Step 2: Deployment

1. [ ] **Azure OpenAI embedding adapter:**
   - create the Azure account and the model deployment;
   - add `providers/azure_openai_embeddings.py` using `httpx`, register it, and test it with mocked HTTP;
   - add `credentials_env` to `EmbeddingConfig`; take the endpoint from an env var, like `OLLAMA_URL`;
   - keep the Azure deployment name separate from the model name, which is stored with each passage to detect model changes;
   - in `company.yaml`, change provider and model and remove the Qwen `query_prefix`;
   - re-ingest every policy, and correct `docs/demo.md` where it says no policy text leaves the machine.
2. [ ] **Set up Atlas and prove it works:** free cluster, a database user for the app, access limited to known IP addresses.
   Check that pymongo can create the vector index there (sources conflict) and that our transactions work, with a one-off script against a throwaway database (the integration tests are localhost-only by rule).
   Do this early: if it fails, the hosting plan changes.
3. [ ] **Check search quality** on the new model with 15–20 HR questions, including ones that should escalate. Use the same model locally and online.
4. [ ] **Package it:** Dockerfile(s) and a production Compose file with Caddy (HTTPS), the app and the service desk. Only Caddy is public; tickets are kept in a volume.
5. [ ] **Test the stack locally under a 1 GiB memory limit** before creating the VM.
6. [ ] **Create the VM and point the domain at it.** Open ports 80 and 443 only, and restrict SSH.
   Check what isn't free (public IP, disk, traffic) and set a budget alert.
7. [ ] **Protect it:** per-user message limits, Anthropic and Azure spending limits, backups of the database and tickets with one tested restore, uptime check.
8. [ ] **Automate releases:** private GitHub repo (there's no remote yet), tests on every push, images built there and not on the VM, one-command release.

### Step 3: Before the first real customer

1. [ ] **Microsoft sign-in (Entra ID)** as a second way to sign in, using the OpenID Connect standard so Google or Okta can follow.
   - The company's IT registers the app in their own directory, chooses who can use it, and gives a group the HR role.
   - Config holds the directory id and app id, plus the name of the env var with the secret. Each company chooses which sign-in methods to allow.
   - First sign-in matches the work email to the employee record, then stores Microsoft's permanent id for that person. Someone who started with an invite keeps the same account.
   - Test with a directory of our own containing demo people.
   - To decide: what happens to someone's open session when they're disabled in Microsoft (sessions have no time limit today).

### Not in the MVP

Disabling accounts and slowing down repeated wrong passwords (dropped 2026-12-29 to keep the MVP small; revisit before a real customer).

The agent speaking first, persona and memory, Jira, XP, a manager portal, and editing the blueprint or service catalogue in the browser.

## Open (needs a decision)

- **Who owns which config, and where HR content lives.**
  Found reviewing `blueprint.py` (HR won't edit YAML).
  Proposal: deployment config (connectors, LLM, timezone) stays in files + env vars; HR content (blueprint, policies, persona, custom fields, progression, company rules) moves to MongoDB, edited in the admin console, with YAML only as demo seed / import-export.
  Also: validation should return structured `(path, message)` problems instead of sentences so the console can highlight fields.
  Matters from: onboarding engine / admin console.
  Same question for `service_desk.yaml` (owned by IT): today a change needs an app restart, like every config file.

- **No allowed-value list for standard attributes.**
  Found reviewing `common.py` / conditions.
  `employment_type: [full-time]` (instead of `full_time`) in a condition loads fine and silently matches nobody. Custom fields can declare `allowed_values`; `role`, `location` and `employment_type` can't. Since component 3 this applies to policy `applies_to` too: `location: [Londn]` uploads fine and the policy reaches nobody.
  Partly handled 2026-12-29: HR picks a new hire's location and employment type from `employee_options`, but conditions aren't checked against it yet.
  Option: optional `allowed_values` for standard attributes in `company.yaml`, checked by `validate_conditions`.

- **Warn when a blueprint task uses a disabled connector.**
  Found reviewing `not_connected.py`.
  E.g. a task that uses `ticketing` while it's switched off: the handoff becomes a "not connected" problem, which is invisible to HR at config time. (The demo now has the file-backed desk on, so it doesn't show there.)
  Option: a `check_config` warning (not an error).

- **Blueprint `connector_action.params` aren't validated.**
  Found reviewing `blueprint.py`.
  Action names are checked against the catalog, but params aren't, e.g. `hr.update_employee` with `fields: [salary]` loads even though `salary` isn't in Frappe's `writable_fields`. Fails only at runtime.

- **Frappe settings aren't cross-checked against `company.yaml` and the field maps.**
  Found reviewing the `value_map` fix and `frappe_hr.py`.
  A writable field that isn't in `field_map` / `custom_field_map` is sent to Frappe under its canonical name, which probably isn't a Frappe field. And `custom_field_map` keys aren't checked against the company's declared `custom_fields`, so a mapped-but-undeclared field passes through unconverted.
  Option: `validate_connectors` gets the company's custom-field names and checks both.

- **Avatar image files don't exist.**
  Found reviewing `persona.py`.
  `config/company.yaml` lists `/static/avatars/{wren,robin,finch}.png`; no files exist. Left until there's a web app. Option then: `check_config` verifies each catalog path exists.

- **One timezone for the whole company.**
  Found reviewing `company.py`.
  `timezone: Europe/London`, but employees are also in Austin. Deadlines are dates, so they're fine; time-of-day nudges ("due today", sent at 9am London) would reach Austin at 3am.
  Option: timezone per location (a map in config) or per employee (from the HR system).
  Matters from: deadline reminders (deferred, see Good to haves). Until then only "what day is today" uses it, when working out due status.

- **With the HR connector off, there's no onboarding at all.**
  Found reviewing `not_connected.py`.
  The onboarding engine needs the `Employee` record (role, location, start date) to pick the blueprint tasks and their deadlines. `NotConnectedHR.get_employee` raises, so a company without an HR system that has an API gets no plan, not just fewer automated tasks. The demo has Frappe on, so it doesn't show today.
  Option: a "manual" HR adapter that reads employee records HR enters in the admin console (MongoDB). It's a real adapter, so no agent code changes.
  Matters from: onboarding engine (plan instantiation).

- **Removing a custom field silently lifts policy restrictions.**
  Found building policy search (`policies/store.py`).
  If HR deletes a custom field that a stored policy's `applies_to` uses, the vector index stops filtering on it, so that policy becomes visible to everyone. Nothing warns.
  Option: `ensure_ready` (or `check_config` with database access) checks stored policies' `applies_to` against the current attributes and refuses to start, naming the policies to fix.

- **Retrieval misses answers phrased in different words.**
  Found trying the demo policies (component 3).
  For "How much holiday do I get?", an Austin contractor's right answer (Contractor Guide → Time off, "Contractors don't receive paid leave") ranks 4th, below unrelated remote-work passages; for "Do I get paid time off?" it ranks 1st. Scores also don't separate relevant from irrelevant well (≈0.71–0.76 for both here), so a fixed score cut-off for "I don't know" won't work.
  Planned (docs/build-plan.md, component 5): the agent judges relevance and searches again with rephrased wording.
  Still open: compare `qwen3-embedding:8b`; add keyword search alongside vectors for exact terms ("I-9", "P45"). Decide with the evaluation set (component 14).

- **A finished task can't be reopened.**
  Found building `onboarding/plan.py`. Done and skipped are final, even for HR, so a task marked done by mistake stays done. Reopening needs a `task_reopened` event and progression subtracting the earlier completion, otherwise completing it again would count XP twice.
  Option: an HR-only reopen that records `task_reopened`; progression counts a task's XP only if its latest event is a completion.

- **A failed handoff isn't retried.**
  Found building `onboarding/plan.py` (`ready_handoffs`). Once opening a ticket fails, the task keeps a `problem` and is never retried automatically, so a service desk that was only briefly down leaves the task for a person. Retrying on every refresh instead would pile up failure events while the service desk is switched off (as in the demo).
  Option: retry only failures the adapter marked `retryable`, with a back-off; or an HR "try again" button in the console.

- **Duplicate handoff tickets (crash, or two refreshes at once).**
  Found planning component 4. Opening a `human_handles` handoff is two steps: create the ticket in the service desk, then save it in the plan. They can't share a transaction (the service desk is outside MongoDB), so:
  - a crash or MongoDB outage between them leaves a ticket the plan doesn't know about, and the next refresh opens a second one;
  - two refreshes of the same plan at once (the web app and the agent loading it together) both see the handoff as ready and both create a ticket; only one is recorded, the other is orphaned in the service desk. More likely than the crash case.
  Accepted for the POC (decided building the onboarding service): the worst case is IT closing a duplicate.
  Options: save "handoff starting" before calling the service desk (the version check lets only one refresh claim it) and flag stuck ones to HR instead of retrying; a per-employee lock in the service (single app instance only); or, per ticketing adapter, tag tickets with our own reference (employee + task id) and look it up before creating a new one.
  Matters from: Jira adapter (component 11), when tickets are really created. The demo desk (`file_ticketing.py`) already creates them, but a duplicate there only costs a demo `resolve`.

- **Conversations grow without limit.**
  Found building conversation storage (component 5). Every turn sends the whole history, so long conversations cost more per message and slow down, and one MongoDB document is capped at 16 MB. Old context notes and tool results stay in it too.
  Options: start a new conversation after N turns or a day of silence (the CLI already has `--new`); or compact old turns into a summary. Matters from: the employee web app, where one conversation may run for weeks.

- **A turn whose save conflicts has already done its work.**
  Found building the CLI (component 5). Tools run during the turn, the conversation is saved after it. If another turn (a second tab) saved first, this turn's messages are dropped, though its actions happened (the action log and plan events still record them). The CLI reloads the latest version and says so.
  Mostly handled 2026-12-29: the web chat refuses a second turn while one is running (one server). It can still happen between the web chat and the terminal chat, until that is removed, or if we ever run several servers.

- **The whole service desk catalogue is in the tool schema.**
  Found building `raise_service_request`. Every request type and option is written into the tool's input schema, which goes with every model call (cached, but it grows the prompt). Fine for the demo's ~20 options; a real catalogue of hundreds of applications would be too much.
  Option: a `find_service_options(request_type, search)` lookup tool, with `item` checked in `propose` instead of by the schema.
  Matters from: the first real catalogue.

- **Service desk tickets are found by work email.**
  Found building `get_my_requests`. The service desk is asked for tickets whose requester email matches the employee's, so if HR changes their email, older tickets disappear from "my requests". Jira identifies reporters by account id, not email.
  Option: the Jira adapter resolves the email to an account once and searches by that; or store the employee's ticket ids ourselves (org-owned).
  Matters from: Jira adapter (component 11).

- **Changing filterable attributes rebuilds the search index.**
  Found building `policies/store.py`.
  `mongodb-atlas-local` rejects updating a vector index, so a config change that alters it (new filterable custom field, new vector size) drops and recreates it at startup; search is unavailable for a few seconds, and two instances starting at once could race. Fine for one instance; revisit for multiple app instances.

- **Service addresses are configured two ways.**
  Found building component 3. MongoDB and Ollama addresses come from env vars (they differ between a laptop and Compose), but Frappe's `base_url` is in `company.yaml`.
  Option: move connector addresses to env vars too (config names the variable, like `credentials_env`). Matters from: Docker Compose packaging.

- **MongoDB has no authentication.**
  Found writing `docker-compose.yml`. Fine for local development (bound to 127.0.0.1 only), not for a company deployment.
  Option: root user + app user with credentials from `.env`, `MONGODB_URI` carrying them. Matters from: Docker Compose packaging.

## Decided, not yet implemented

- **XP is calculated from stored events.**
  Decided planning component 4. The event catalog and the `xp_rules` check against it are done (`models/core/events.py`). Still to do: progression reads a user's events and adds up XP with the current rules (no subscribers, nothing awarded or stored). Per-task XP overrides from the blueprint must reach that calculation (e.g. carried on the `task_completed` event or looked up in the plan).
  Implement in: progression.

- **A dependency on a task that doesn't apply to the employee counts as done.**
  Found reviewing `blueprint.py`. E.g. a task depending on London-only `right-to-work-uk` must not block an Austin hire.
  Implement in: onboarding engine (plan instantiation).

- **Agent-written memories need the user's OK.**
  Found reviewing `memory.py`. A user may mention something sensitive in passing; saving it silently may surprise them.
  Decided: the agent proposes each memory and the user accepts or rejects it via confirmation events. Later, this can become a toggle (e.g. auto-save).
  Implement in: persona + user memory / agent core.

- **Memory storage: one record per memory, linked by `user_id`.**
  Found reviewing `memory.py` (one list per user lets simultaneous edits overwrite each other). The model is already changed (`MemoryItem` has `user_id`).
  Storage still needs, since MongoDB has no foreign keys: an index on `user_id`; every query filtered by `user_id`; the 50-per-user cap checked before insert (count-then-insert can rarely allow 51 under concurrent saves, acceptable for the POC); a user's memories deleted with the user.
  Implement in: persona + user memory (storage).

- **Memory items must not act as instructions.**
  Found reviewing `persona.py` and `memory.py`.
  User- (or agent-) written text that reaches the prompt. Personality notes and a renamed agent's name are already quoted as data in `agent/prompt.py`; memory items need the same treatment (quoted, marked as not instructions, below safety and company rules).
  Implement in: persona + user memory.

- **Tools act only on the signed-in user's own record.**
  Found reviewing `adapters/interfaces/hr.py`: `get_employee` / `update_employee` take any `employee_id` (the engine and HR need that).
  Rule: tools the model can call take the employee id from the user's session, never from the model's input, so "look up HR-EMP-00002" or a manipulated prompt can't reach someone else's data. The company rule "never share another employee's personal information" is prompt text, not access control; code must enforce it.
  Implement in: agent core (tool definitions).

- **Handle an answer that breaks off halfway.**
  Found reviewing `anthropic_llm.py`. `LLMError` can arrive after some `TextDelta`s have already reached the employee's screen, with no `TurnComplete` (now stated in the `LLMProvider.stream_turn` contract). The adapter can't fix it: the text can't be unsent, and a silent retry would repeat it.
  Decided: the agent core sends a typed SSE event (e.g. `interrupted`) so the client marks the message as cut off, says a speakable apology in the agent's voice (offering a retry only if `retryable`), and leaves the partial text out of history.
  Implement in: agent core (chat loop / SSE events).

- **Only stable layers in the system prompt; changing state goes in the messages.**
  Found reviewing `anthropic_llm.py` (caching). Requests are sent as tools → system → messages, and the cache only matches an identical start. A system layer that changes mid-conversation (plan progress "3 of 11 done", today's date, task status) makes the whole conversation history miss the cache on every call.
  Rule: system segments in order platform rules → company rules → persona, with nothing that changes during a conversation; changing state goes after the history. Done in `agent/prompt.py` (`system_prompt` takes no date or plan; `turn_context` carries them).
  Done: the context note travels as the first part of the employee's message (docs/design.md → component 5 decisions).
  Still to check once real prompts run: caching silently does nothing if the cached part is under the model's minimum size, so confirm `cache_read_input_tokens` is above 0 (the agent logs usage at debug level).
  Implement in: first live runs.

## Good to haves (not needed for the POC)

- **Badges.**
  Found reviewing `progression.py`; removed from the code and demo config. XP and levels are enough to show progress in the POC. Note: the original spec says badges are *derived from XP*, while the removed `BadgeDef` counted events (and couldn't target a specific task).

- **Policy versioning.**
  Removed during the `policy.py` review (the original spec asked for it): re-uploading a policy currently replaces it. A versioned design would keep old versions, use `effective_date` to pick the one in force, and cite the version in answers.

- **Proper labels for fields in spoken messages.**
  Found reviewing `not_connected.py`. Messages now use `field_label()`, which only replaces underscores ("tshirt size", "visa expiry"). A real label ("T-shirt size", "Visa expiry date") would need an optional `label` on `CustomFieldDef` (and for standard fields), passed to the adapters that write messages.

- **Blueprint edits don't reach existing plans.**
  Decided planning component 4: a plan copies its tasks from the blueprint when it's created, so later edits to the blueprint (new task, changed deadline or owner) only affect new hires.
  Future improvement: a "re-sync plan" action that applies blueprint changes to in-flight plans without losing task progress.
  Same for employee changes: v1 only follows a moved start date (due dates recalculated). A change of location, role or employment type would change which tasks apply (London → Austin swaps the right-to-work check for the I-9), but the plan keeps its original tasks.

- **Mirror plan progress into the HR system.**
  Decided planning component 4 (docs/build-plan.md, open question 3): in v1, HR sees onboarding progress only in our admin console. Frappe has its own "Employee Onboarding" checklist, and HR would rather see one up-to-date picture in the system they already use, so long term both should always match.
  Future improvement: an optional HR-adapter capability that keeps the HR system's onboarding checklist in step with our plan (every task status change pushed). Optional, because not every HR system has an onboarding checklist.

- **Handoffs land in the owner's own task list.**
  Found planning component 4. The people who handle `human_handles` tasks (IT, a manager, HR) are employees too, so they'll have their own agent. In v1 they only see the handoff in their own system (e.g. a service-desk ticket), and the task is ticked off by the ticket closing, the new hire or HR.
  Future improvement: a handoff also becomes a pending task in the owner's own agent, separate from any HR blueprint (work assigned *to* them, not their own onboarding), and they can mark it done there. Needs owners resolved to real employees, not just a label like "IT Service Desk".

- **Deadline reminders.**
  Decided planning component 4: not needed for the MVP. The engine works out each task's due status (upcoming / due today / overdue) from today's date whenever the plan is loaded, so the agent can answer "what's due?", but nobody is reminded proactively.
  Now planned: the agent raising due-soon and overdue tasks when a chat opens is part of component 6 (initiative, docs/build-plan.md). Still deferred: the web app shows a badge; overdue `human_handles` tasks reach HR (and later the owner's own agent); a "due soon" status with its window as a `company.yaml` setting; push channels (email, Teams) once they're in scope. Pushed reminders need a scheduler (new dependency) and per-location timezones (see "One timezone for the whole company").

- **MCP.**
  Decided planning component 5: tools run in-process in v1 (docs/design.md → component 5 decisions). Two later uses:
  - expose our tools through a thin MCP server so other MCP clients (another internal agent) can use them. The employee id must come from the connection's authentication, never from tool input;
  - an MCP client in the core, so a company can plug in MCP servers it already runs (IT assets, wiki). Their read/write hints can't be trusted, so the company would mark which tools need confirmation in config.
  Needs the `mcp` package (dependency approval).

- **Let HR switch tools off.**
  Found reworking `agent/tools/catalog.py`. Tools are offered or left out only by connectors and config files (no ticketing → no service desk tools). A company may also want to turn one off on purpose, e.g. no escalation emails, or no service desk requests while the desk is being migrated.
  Option: `disabled_tools: [escalate]` in `company.yaml`, checked against the names in `TOOLS` (a typo fails at load) and applied in `build_tools`; a tool's own `from_setup` stays as it is.

- **Escalation routing by topic.**
  Found reviewing `company.py`. There's one `escalation` contact for everything, so a laptop question and a payroll question both go to the People Team. Routing by topic (IT → IT Service Desk, pay → Payroll) would be a natural next step.
