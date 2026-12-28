# Running the demo

A walkthrough of the MVP for an audience: HR starts onboarding for a new hire, IT handles a ticket, and the new hire chats with their agent (Wren). It shows three ways a task gets done: by the employee, by the agent (after the employee confirms) and by the system (when IT resolves the ticket).

Everything runs on one Mac from the repo root. Only the LLM (Anthropic) is outside it.

## Once, ahead of time

Docker Desktop and Ollama (with `qwen3-embedding:4b` pulled) must already be installed.

```bash
uv sync
cp .env.example .env        # put ANTHROPIC_API_KEY in it (with credit on the account)
uv run pytest               # sanity check, fully offline
```

## Before each showcase

Start Docker Desktop and Ollama, then:

```bash
./scripts/demo_reset.sh
```

It checks that Docker, Ollama and `config/` are all fine before touching anything. Then it asks for confirmation and:

1. takes MongoDB down and **deletes all its data** (plans, conversations, policies);
2. clears the demo service desk (`var/demo-tickets.json`), so the first ticket is DESK-1 again;
3. brings MongoDB back up and waits until vector search is ready;
4. ingests the demo policies.

Use `--yes` to skip the question when rehearsing.

## The walkthrough

First, start the web app and create the HR account (the reset deletes accounts too):

```bash
uv run --env-file .env uvicorn onboarding_agent.api.app:app --reload
uv run python -m onboarding_agent.onboarding.cli invite-hr anna@larkspur.example   # in a second terminal
```

Use the code at http://localhost:8000/set-password and sign in as Anna: that window is **HR**. Open two terminals in the repo root: **IT** and **Priya**.

| # | Where | Action | What to point out |
|---|---|---|---|
| 1 | HR | Enter `HR-EMP-00001` and click **Start onboarding** | A plan built from the blueprint for a London full-timer. The laptop ticket opens itself. |
| 2 | IT | `uv run python scripts/demo_desk.py list`, then `... show DESK-1` | The ticket that landed in the service desk, with who it's for and when it's needed. |
| 3 | Priya | `uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00001 --new` | See the prompts below. |
| 4 | IT | `uv run python scripts/demo_desk.py resolve DESK-1` | IT closes the ticket. |
| 5 | Priya | (same chat) "Is my laptop sorted yet? What's still pending?" | Wren sees the task is now done; nobody told her. |
| 6 | HR | Click **All plans**, then `HR-EMP-00001` | Three tasks done by three different routes (employee, agent, system), each with who did it and when. For the full audit trail, run `uv run python -m onboarding_agent.onboarding.cli events HR-EMP-00001` in a terminal. |

Prompts for step 3:

- "Hi! I'm new. What's on my onboarding list, and what's happening with my laptop?"
- "Thanks, that intro was helpful, you can tick off the welcome chat."
- "My t-shirt size is M and I'm vegetarian. Can you save those?" A **confirmation** appears; answer `y`.
- "How much annual leave do I get?" An answer with **citations** to the policy.

**Service desk requests** (same chat, after step 5):

- "Can I get access to Salesforce? I need it to look at client accounts." A **confirmation** shows the ticket; answer `y`. Then in the IT terminal, `scripts/demo_desk.py list` shows it.
- "Can I join the production database group?" Wren says no and offers what Priya *can* join: that group is for engineers only (`config/service_desk.yaml`).
- "What tickets do I have open?" Wren lists the laptop ticket and the Salesforce request, with their status from the service desk.

**Optional contrast:** start onboarding for `HR-EMP-00003` and chat as Sam, an Austin contractor. His plan has the I-9 and contractor-agreement tasks instead, and policy answers are filtered to him ("Contractors don't receive paid leave"). Same code; the config decides.

## HR uploads a policy

This shows that Wren answers only from policies HR has uploaded, and that a new policy is live straight away. The showcase policy is a Word document, `seed/showcase/learning-and-development.docx`. The reset doesn't load it, so every demo starts without it.

| # | Terminal | Command / prompt | What to point out |
|---|---|---|---|
| 1 | Priya | "Do I get any paid study leave for exams?" | No policy covers it, so Wren says she doesn't know, won't guess, and offers to pass it to the People Team. |
| 2 | HR | `uv run python -m onboarding_agent.policies.cli ingest seed/showcase/policies.yaml` | HR uploads a Word file. It's parsed by its headings, split into passages and embedded locally (Ollama), so no policy text leaves the machine. |
| 3 | HR | `uv run python -m onboarding_agent.policies.cli list` | It's stored, with who it applies to (full-time and part-time only). |
| 4 | Priya | (same chat) "Can you check again? And is there a learning budget?" | Same chat, no restart: 3 days' study leave and £1,000 a year, each cited to a section of the new policy. |
| 5 | Sam | `uv run --env-file .env python -m onboarding_agent.agent.cli HR-EMP-00003 --new`, then "Is there a learning budget I can use for courses?" | Sam is a contractor, so the policy isn't searched for him at all. He gets "I don't know" and an offer to escalate. |

Extras, if asked:
- `policies.cli search "study leave" --attr employment_type=full_time` shows the raw passages a full-timer would get, with their scores.
- Uploading again with the same `policy_id` replaces the policy, and `policies.cli delete learning-and-development` removes it.
- `.md` and `.pdf` work the same way as `.docx`; the manifest names the file.

In rehearsal, Wren once apologised in step 4 that her "earlier answer missed it". It didn't: the policy wasn't there yet. If she does that, it's a good moment to point out that the policy was only just uploaded.

## Gotchas

- **The saved T-shirt size disappears when the chat ends.** The demo HR system (`seed/employees.yaml`) keeps the agent's writes in memory until that process exits. The task stays done, but the HR page doesn't show the field. Point to the task status instead.
- **Run every command from the repo root.** Paths in `config/company.yaml` (employees file, tickets file) are relative to where you run the command.
- **Wren only notices the resolved ticket on your next message.** There are no push notifications yet, so ask her (step 5).
- **The live model varies.** Haiku's wording changes from run to run, and the answers occasionally have small slips: a policy citation on the leave balance, which comes from the HR system, and a task list slightly out of date order. Rehearse once on the day.
- **Network:** only the Anthropic API needs internet.
