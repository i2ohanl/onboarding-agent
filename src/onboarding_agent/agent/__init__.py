"""Agent core (component 5): prompt assembly, tool loop, confirmations, action log.

A turn goes in, a stream of typed events (``models/agent/events.py``) comes out.
The core never prints or sends anything itself: the CLI and the chat API are
just different consumers of the same events (principle 7).

What's where:

* The turn loop
  * ``agent.py``: the heart. Takes the employee's message, calls the model, runs
    the tools it asks for, handles confirmations, streams events out.
  * ``citation_filter.py``: used by ``agent.py``; turns ``[P1]`` markers in the
    streamed text into ``citation`` events, so the text stays speakable.
* What the model is told
  * ``platform_rules.py``: the fixed safety and accuracy rules (first prompt layer;
    no company can change them).
  * ``prompt.py``: builds the system prompt (platform rules → company rules →
    persona) and the per-turn context note (today's date, plan progress).
* ``tools/``: what the model can call (``catalog.py`` lists them all).
* ``stores/``: MongoDB storage, one per privacy owner: conversations
  (employee-owned) and the action log (company-owned).
* Starting it and talking to it
  * ``wiring.py``: builds a ready agent from config (adapters, stores, tools);
    shared by every client.
  * ``cli.py``: the terminal chat, the first client of the event stream.
"""
