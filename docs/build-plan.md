# Build plan and open questions

What's built, what comes next, and the questions raised along the way. For set-up, see the [README](../README.md).

## Build plan

Where this could go beyond onboarding (exploration, not planned): [towards-a-personal-assistant.md](towards-a-personal-assistant.md).

1. ✅ Core models and validation
2. ✅ Adapter layer (HR/Ticketing/LLM interfaces, Frappe HR, Anthropic, email/calendar/ticketing stubs)
3. ✅ Policy ingestion and search (PDF/DOCX/MD → chunk → embed → MongoDB vector search)
4. ✅ Onboarding engine (plan instantiation, state, HR sync, due status, domain events; reminders deferred, see TODO.md)
5. ✅ Agent core (tool loop, prompt assembly, confirmations, action log, conversation storage, CLI chat)
   - Policy answers: the agent judges whether the retrieved passages actually answer the question (no score cut-off: relevant and irrelevant passages score in the same range). If they look weak, it searches again with rephrased wording ("holiday" → "paid leave / time off") before saying "I don't know" and escalating. Found in component 3: the same question ranked the right passage 1st or 4th depending on wording.
6. Initiative: the agent speaks first (design parked 2026-12-09, not started)
   - Use cases, with what each one waits on: [initiative.md](initiative.md).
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
2. **Frappe HR hasn't been run live.** The demo uses the MongoDB HR adapter (starting from `seed/employees.yaml`) until it is; the Frappe settings stay in `company.yaml`, commented out. MongoDB vector search is now verified against `mongodb-atlas-local` (integration tests). The Frappe adapter is still only tested against mocked HTTP responses shaped like Frappe's documented `/api/resource` and `/api/method` APIs; the leave-balance method name (`hrms...get_leave_details`) in particular needs a live check.
3. ~~**HR sync for onboarding tasks** (component 4).~~ **Decided:** no mirroring into Frappe's "Employee Onboarding" doctype in v1; HR sees progress in our admin console, and `HRProvider` needs no new methods. Sync is one-way: a moved start date in the HR system recalculates due dates. Mirroring is logged in TODO.md as a future improvement.
