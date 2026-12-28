# Towards a personal assistant

Exploration notes, not a plan. Started 2026-12-09, after components 1–5.
Ideas for turning the onboarding agent into something that feels like a human
personnel assistant. Expand on them here; move anything decided into
[build-plan.md](build-plan.md).

## Starting point: primitives, not applications

Leave requests, expenses, payslips, ... are just more connectors and tools.
They grow the agent sideways, not into something different, and that list can
grow and shrink forever.

The same goes for an **agent network** (the new hire's agent talking to the
manager's agent). Underneath it's a connector (the other agent), a tool call and
a trigger. What it does add is **authority between two principals**:
- Can Maria's agent commit to a meeting without asking her?
- What may my agent reveal about me to hers?

Almost everything reduces to a few primitives:

| Primitive | Meaning | Status |
|---|---|---|
| Perceive | read systems, receive events | have it: connectors, policy search, domain events |
| Act | change things, with consent | have it: tools + confirmations |
| Remember | know the person over time | partly: privacy split; memory in component 10 |
| Initiate | start something unasked | missing: component 6 |
| Judge | decide what it may do without asking | missing: see "Authority ladder" |
| Learn | adapt by watching, not only by being told | missing: see "Learning by watching" |

Every "application" is these primitives plus configuration (a new blueprint, a
connector, a trigger). Onboarding is the first configuration. That fits
principle 1 (company-configurable, not company-specific).

## Directions considered

These are ways the agent could become different, not just bigger.

1. **Who starts the conversation**: reactive → proactive (initiative).
2. **How long it lasts**: one journey → the whole employee lifecycle. The
   blueprint → per-person plan engine is journey-agnostic, so offboarding, role
   changes, parental leave and relocation are new blueprints plus something
   that starts each journey.
3. **What it knows about you**: stateless → personal.
4. **Who it talks to**: tools → other agents (see above: mechanically a
   connector; the new part is authority and consent).
5. **Who it works for, and what the organisation learns**: the employee's
   advocate, paid for by the company. Anonymous patterns feed back to HR:
   - unanswered questions show gaps in the policies;
   - tasks where people get stuck show weak spots in the blueprint.

   HR learns this without seeing any conversation.

## Initiative (component 6)

Use cases: [initiative.md](initiative.md). The full design is parked in [build-plan.md](build-plan.md), component 6. In short:
- **Trigger → decide → speak → deliver.**
- Rules decide whether to speak, the LLM decides how.
- A "from the system" note starts the turn.
- It may propose, never act without confirmation.
- Start pull-based: the agent catches you up when a chat opens.

## Personalisation without a "project prompt"

The current component 10 plan is a project prompt: persona overrides plus up to
50 free-text memories, all of them in every prompt. Cost grows with every item,
stale items crowd out useful context, and it only changes how the agent
*talks*, not what it *does*.

**Principle: anything the code can act on should be data the code acts on.
Only what needs judgement goes to the model, and only when it's relevant.**

| Layer | Example | Mechanism | Status |
|---|---|---|---|
| Who you are | role, location, contract type | HR record → which policies and tasks apply | done |
| Where you are | what's done, due, stuck | plan → per-turn context note | done |
| How you like to work | name, working hours, reminder frequency, short vs detailed | **typed preferences** from a catalogue in config (like custom fields with allowed values); set by a tool after confirmation; **read by code** (initiative timing, delivery) | idea |
| What you've told me | "relocating from Lisbon" | **retrieved memory**: a `recall` tool, like policy search, instead of injecting every item | idea |
| How it sounds | tone, name, avatar | persona, below the safety and company rules | exists |

Effect on the current models: `MemoryItem.kind = "preference"` (free text)
becomes the typed catalogue, and `fact` is what's left. Memory moves from always
in the prompt to a lookup.

Preferences are useful, but still not enough to feel like a human assistant.
The three mechanisms below go further.

## What a human assistant does

1. Briefs me on what happened since we last spoke.
2. Summarises what's pending: "you have these pending, you can realistically
   tackle these today, and I can help by doing this, this and this".
3. Eventually replies to emails itself, and decides whether it should, or
   whether it needs approval first.

Behind these are three mechanisms: **a picture of your work**, **delegated
authority used with judgement**, and **learning you by watching**.

### 1. The agenda: one picture of everything on your plate

Briefing and "realistic today" are both *views* over one model that code
computes:

```
AgendaItem: what · source (plan, ticket, request, later email/calendar)
            · waiting on: you / me (the agent) / someone else
            · due · effort · blocked by · what I can do about it
```

- **Briefing** = the changes to the agenda since your last visit ("IT resolved
  your laptop ticket; your right-to-work check is now overdue").
- **Realistic today** = fit your items into the time available, by due date and
  effort. A rule, not a guess.
- **"I can help by…"** comes from the "what I can do" field:
  - "I can fill in your bank details if you give them to me."
  - "Your laptop ticket has been open 4 days. Shall I chase IT?"
  - "The handbook is 40 pages. Want the 5 things that apply to you?"

Builds on: plan, tickets, service requests, domain events. The agenda unifies
them and replaces none of them. Email and calendar become extra sources later.

Missing:
- effort estimates on blueprint tasks;
- "waiting on whom" for every source;
- a map from item kinds to the agent's offers.

Open questions:
- How much time does the person have today, without a calendar? Ask them?
  Infer it from their start date (day 1 is mostly meetings)?
- Is "realistic today" pure rules, or rules plus LLM narration?
- Does the briefing replace the per-turn context note, or sit next to it?

### 2. Authority ladder: act or ask?

Today every change needs a yes/no. A human assistant knows what they may do
without asking.

| Level | Behaviour | Email example |
|---|---|---|
| inform | tells you, does nothing | "You got an email from Payroll." |
| draft | prepares it and asks (today's confirmation) | "Here's a reply. Send it?" |
| act and tell | does it, then reports it in the briefing | "I confirmed your 1:1 time with Maria." |
| act | does it quietly | filing a newsletter |

**The LLM judges, rules permit.**
- The LLM classifies the situation, e.g. a routine scheduling reply to a
  colleague vs a question about your salary.
- Rules map that class, plus the action's risk, to the highest level allowed.
  Risk factors:
  - can it be undone?
  - does it go outside the company?
  - does it commit you to something?
- The company sets the ceiling (e.g. never email outside the company without
  approval). The employee sets their level within it.

**Earned trust.** The action log already records every accept and reject. After
repeated unchanged approvals of the same kind of action, the agent asks for more
authority: "You've approved my last 5 replies to IT unchanged. Want me to just
send those from now on?" It asks for permission to need less permission.

Email is out of scope for v1 (stubs only), but the ladder isn't. It can be shown
with existing actions (service requests, updating details).

Open questions:
- What is a "kind of action"? Tool name? Tool + recipient? A class the LLM
  picks?
- How does trust go down again? One reject, a decay over time, an explicit
  "always ask me"?
- Can "act and tell" be undone? Undo needs a reversible action, or a
  compensating action (cancel the ticket).
- How does HR set the ceiling? Per tool, per risk factor, per class?
- Audit: every action taken without asking must be in the action log with the
  level it ran at.
- What if the classifier is unsure? Fall back to the level below.

### 3. Learning by watching

Preferences are what you *tell* the agent. A human assistant also *notices*:
- you always deal with tasks in the morning;
- you rewrite drafts to be shorter;
- you ignore handbook reminders.

**Observations with evidence**, from data we already record (events, the action
log, conversation timing):
- They're never used silently. The agent raises one: "I've noticed you usually
  tackle tasks first thing. Shall I brief you in the morning?"
- If you confirm, it becomes a preference or a change of authority level
  (data that code acts on).
- If you decline, it's dropped (and not raised again for a while).

Transparent, reversible, still not a prompt.

Open questions:
- Who detects patterns: rules per observation kind (testable) or an LLM over
  activity summaries (flexible)?
- How much evidence before raising one, and how often may the agent raise them?
- Ownership: built from org data (events) but about one person. It must be
  user-owned, and HR must never see it (principle 5).

## How it fits together

```
           ┌──────────── observations tune ───────────┐
           ▼                                          ▼
    preferences / authority                    when to brief
           │                                          │
agenda ──► initiative (triggers on agenda changes) ──► briefing
           │                                          │
           └─► authority decides: "I did X" vs "Shall I do X?"
```

The story: perceive → act → remember → **initiate** → **judge** → **learn**.

## Possible effect on the build plan (not decided)

- Component 6: initiative → **agenda + briefing + initiative**.
- Component 10: persona + memory → **preferences, retrieved memory, authority
  ladder, observations**.
- Scope: email replies need email out of the v1 "stubs only" boundary
  (CLAUDE.md), and calendar the same for "scheduled today".
