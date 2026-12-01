"""Agent core (component 5): prompt assembly, tool loop, confirmations, action log.

A turn goes in, a stream of typed events (``models/agent/events.py``) comes out.
The core never prints or sends anything itself: the CLI and the chat API are
just different consumers of the same events (principle 7).
"""
