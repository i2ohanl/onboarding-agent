# TODO — deferred decisions

Unplanned things found while reviewing the code, which we chose not to handle yet.
Planned work belongs in README → Build plan / Open questions, not here.

Each item: what it is, where it was found, status, and when it starts to matter.

## Open (needs a decision)

- **Who owns which config, and where HR content lives.**
  Found reviewing `blueprint.py` (HR won't edit YAML).
  Proposal: deployment config (connectors, LLM, timezone) stays in files + env vars; HR content (blueprint, policies, persona, custom fields, progression, company rules) moves to MongoDB, edited in the admin console, with YAML only as demo seed / import-export.
  Also: validation should return structured `(path, message)` problems instead of sentences so the console can highlight fields.
  Matters from: onboarding engine / admin console.

- **No allowed-value list for standard attributes.**
  Found reviewing `common.py` / conditions.
  `employment_type: [full-time]` (instead of `full_time`) in a condition loads fine and silently matches nobody. Custom fields can declare `allowed_values`; `role`, `location` and `employment_type` can't. Since component 3 this applies to policy `applies_to` too: `location: [Londn]` uploads fine and the policy reaches nobody.
  Option: optional `allowed_values` for standard attributes in `company.yaml`, checked by `validate_conditions`.

- **Warn when a blueprint task uses a disabled connector.**
  Found reviewing `not_connected.py`.
  `laptop-setup` uses `ticketing`, which is off, so in the demo the agent will say the service desk isn't connected. Intended, but invisible to HR at config time.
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

- **Progression event types aren't checked against real events.**
  Found reviewing `progression.py`.
  An XP rule for `task_complete` (typo) loads fine and silently awards nothing. Needs the list of domain events, which doesn't exist yet.
  Option: an event catalog (like `CONNECTOR_ACTIONS`) that `ProgressionConfig` validates against.
  Matters from: onboarding engine (domain events) / progression.

- **One timezone for the whole company.**
  Found reviewing `company.py`.
  `timezone: Europe/London`, but employees are also in Austin. Deadlines are dates, so they're fine; time-of-day nudges ("due today", sent at 9am London) would reach Austin at 3am.
  Option: timezone per location (a map in config) or per employee (from the HR system).
  Matters from: onboarding engine (deadline nudges).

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
  Options: return ~5 passages and let the agent judge relevance (current plan); let the agent search again with rephrased queries (component 5); compare `qwen3-embedding:8b`; add keyword search alongside vectors. Measure with the evaluation set (component 13).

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

- **User personality notes and memory items must not act as instructions.**
  Found reviewing `persona.py` and `memory.py`.
  Both are user- (or agent-) written text that reaches the prompt. Wrap them as quoted style preferences, clearly marked as not instructions, below safety and company rules.
  Implement in: agent core (prompt assembly).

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
  Rule: system segments in order platform rules → company rules → persona, with nothing that changes during a conversation; changing state goes after the history (e.g. a mid-conversation `role: "system"` message). `SystemSegment` says "stable layers first" but nothing enforces it.
  Also check once real prompts exist: caching silently does nothing if the cached part is under the model's minimum size, so confirm `cache_read_input_tokens` is above 0.
  Implement in: agent core (prompt assembly).

## Good to haves (not needed for the POC)

- **Badges.**
  Found reviewing `progression.py`; removed from the code and demo config. XP and levels are enough to show progress in the POC. Note: the original spec says badges are *derived from XP*, while the removed `BadgeDef` counted events (and couldn't target a specific task).

- **Policy versioning.**
  Removed during the `policy.py` review (the original spec asked for it): re-uploading a policy currently replaces it. A versioned design would keep old versions, use `effective_date` to pick the one in force, and cite the version in answers.

- **Proper labels for fields in spoken messages.**
  Found reviewing `not_connected.py`. Messages now use `field_label()`, which only replaces underscores ("tshirt size", "visa expiry"). A real label ("T-shirt size", "Visa expiry date") would need an optional `label` on `CustomFieldDef` (and for standard fields), passed to the adapters that write messages.

- **Escalation routing by topic.**
  Found reviewing `company.py`. There's one `escalation` contact for everything, so a laptop question and a payroll question both go to the People Team. Routing by topic (IT → IT Service Desk, pay → Payroll) would be a natural next step.
