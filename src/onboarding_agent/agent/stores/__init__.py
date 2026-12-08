"""The agent's MongoDB stores, one per privacy owner (principle 5).

* ``conversations.py``: user-owned. History and pending confirmations; never shown to HR.
* ``action_log.py``: org-owned. What the agent changed for an employee; safe to show HR.
"""
