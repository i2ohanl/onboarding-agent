# Initiative: use cases

Component 6. Started 2026-12-09. This is the list of everything the agent could
raise without being asked. Most of these items can't be built yet. Each one names
what it waits on, so the feature can grow as those dependencies arrive (HR-defined
triggers, personal preferences, agents for other actors, ...).

The pipeline (trigger → decide → speak → deliver) is parked in
[build-plan.md](build-plan.md), component 6. The design will be decided against the use cases marked
**now**.

Status key:
- **now**: possible with what exists today (stored domain events, the plan, today's date).
- **waits on X**: needs X first.

## 1. Keeping the plan moving

| Use case | Trigger | Status |
|---|---|---|
| A task is due soon or due today | The plan's due status (worked out from today's date) | now. A "due soon" window would be a `company.yaml` setting |
| A task is overdue | Due status | now |
| A task the employee does is now unlocked ("now that you've met your manager, shall we set your goals?") | `task_completed` / `task_skipped` on a task whose dependents now have nothing left in `waiting_on` | now. Worked out from the event and the plan, with no new event type (see the rules below) |
| A task the agent can do is ready ("shall I add your T-shirt size to your HR record?") | `agent_does` task, unblocked, not done | now. Speaking only: the action still needs the employee's confirmation |
| A task is stuck on someone else | A blocker in `waiting_on` is a `human_handles` task whose `handoff.opened_at` is older than N days | now. N would be a `company.yaml` setting |
| A handoff is done ("IT has your laptop ready") | `task_completed` on a `human_handles` task | now |
| Someone has been asked to do a task ("IT has been asked to prepare your laptop") | `task_handed_off` | now |
| A handoff failed | `task_handoff_failed` | now |
| The start date moved and deadlines moved with it | `plan_rescheduled` | now |
| HR added or removed tasks in the plan | A plan change event | waits on re-syncing plans with blueprint changes (TODO.md → "Blueprint edits don't reach existing plans") |
| Onboarding is complete: wrap-up and what happens next | `onboarding_completed` | now |

## 2. Milestones on the onboarding timeline

Moments measured from the start date, each with what the agent should cover.
They differ per company, so HR defines them.

| Use case | Trigger | Status |
|---|---|---|
| Welcome before day one, once the plan exists | `plan_created`, no conversation yet | now. It's also the natural opening for the `welcome-chat` task |
| The day before: what to bring, where to go, who to ask for | start date − 1 day | waits on HR-defined triggers |
| Day one: welcome and today's agenda | start date | waits on HR-defined triggers |
| Check-ins at the end of week one and at 30, 60 and 90 days ("how's it going, anything unclear?") | start date + N | waits on HR-defined triggers |
| Probation review coming up: how to prepare, which goals were agreed | probation end date − N | waits on HR-defined triggers and a probation date in the HR record |

## 3. HR windows and deadlines that aren't onboarding tasks

Dates that come from HR rules or policies. Policies are free text today, so
their dates can't be read by code.

| Use case | Trigger | Status |
|---|---|---|
| The benefits enrolment window is closing | start date + window length | waits on HR-defined windows (structured, not read out of policy text) |
| A pension opt-out window is open | start date + window length | waits on HR-defined windows |
| First payday is close: check that bank details are in | Payroll calendar | waits on HR-defined dates (a payroll calendar) |
| Untaken leave expires at year end | Leave balances (already in the HR adapter) + carry-over rule | waits on HR-defined rules (carry-over limit and date) |
| Pro-rated leave in the first year | Start date + leave rules | waits on HR-defined rules |
| Mandatory training is due for renewal | Training records | waits on a training-records connector |
| An HR date field is coming up (e.g. visa expiry) | A date custom field − N | waits on HR-defined triggers on date fields |

## 4. Something that concerns you changed

| Use case | Trigger | Status |
|---|---|---|
| A new or updated policy applies to you | Policy upload with matching `applies_to` | waits on policy events, and personal preferences to judge what's worth raising |
| Your HR record changed (manager, location, employment type) | Change detection in the HR system | waits on HR change detection (polling or webhooks) |
| A service request you raised was resolved or updated | Ticket status from the ticketing adapter | waits on ticket status changes becoming events |

## 5. Following up on earlier conversations

These are built from user-owned data (conversations, memory). HR must never
see that they happened.

| Use case | Trigger | Status |
|---|---|---|
| An escalated question has an answer now, from HR or a newly added policy | Escalation answered | waits on escalations being tracked with replies (email is a stub today) |
| A conversation broke off halfway (a walkthrough left unfinished) | Last conversation state | waits on user memory (component 10) |
| Something the agent offered to come back to ("I'll check the ticket tomorrow") | A commitment the agent recorded | waits on a store of agent commitments |

## 6. Noticing that you've gone quiet

These carry the most risk of feeling intrusive or like surveillance. They should
be opt-in.

| Use case | Trigger | Status |
|---|---|---|
| No visit in N days while tasks are still open | Last visit + open tasks | waits on personal preferences (opt-in, frequency) and a privacy decision |
| You keep returning to the same task without finishing it | Visits per task | waits on personal preferences and a privacy decision |

## 7. For the people around the new hire

Here the person told is not the person whose plan it is.

| Use case | Trigger | Status |
|---|---|---|
| Manager: "Your new hire starts Monday and your first 1:1 isn't booked" | Report's plan + time | waits on agents for other actors (managers first) |
| Task owners (IT, HR) see their handoffs in their own agent's task list | `task_handed_off` | waits on agents for other actors, and owners resolved to real employees (today they're labels) |
| A task was assigned to you | A task-assignment event | waits on agents for other actors and task assignment |
| HR: anonymous patterns ("people often get stuck on X") | Aggregated events | waits on an anonymisation design (principle 5) |

## Rules found while listing these

- **"Unlocked" only speaks for tasks the employee does** (`agent_guides`,
  `agent_does`). When a `human_handles` task unblocks, the system opens its
  ticket straight away, so the news is "someone has been asked"
  (`task_handed_off`), not "you can do this now". Tasks with no dependencies are
  available from the start: they belong to the welcome, not to "unlocked".
- **Due and overdue nudges check `waiting_on` first.** The blueprint makes a
  dependency due no later than the task that waits for it. But a dependency that
  runs late can leave the waiting task overdue while it's still blocked. Then the
  agent should say "this is waiting on your manager's 1:1", not "you're late".
- **Rules decide whether to speak, the LLM decides how.** Each delivered signal
  has a de-duplication key and a cooldown, so nothing repeats. A catch-up raises
  a limited number of items, so it never turns into a wall of nudges.
- **Speak or propose, never act.** Any change still goes through a confirmation.
- **The person told isn't always the person it's about.** A signal carries a
  `recipient_id` (who is told) and a `subject_id` (whose plan or event it's
  about). In v1 they're the same person, but group 7 needs them apart, and the
  privacy check ("may this recipient hear about this subject?") belongs to each
  trigger kind.
- **Delivery doesn't assume the recipient is onboarding.** A manager has no plan,
  but will still have a catch-up.

## Dependencies that unlock more use cases

| Dependency | Unlocks |
|---|---|
| HR-defined triggers (milestones, windows, date fields; config or admin console) | 2, 3 |
| Personal preferences (component 10) | 4 (what's relevant to you), 6 (opt-in) |
| User memory (component 10) | 5 |
| More event sources (policy uploads, ticket status, HR record changes) | 4 |
| Agents for other actors | 7 |
| Plan re-sync with blueprint changes | "HR added or removed tasks" (1) |
