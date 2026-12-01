"""Progression config: event-driven XP and levels. Cosmetic only.

Badges are deliberately left out of the POC (see TODO.md → Good to haves).

XP rules name event types from the catalog in ``models/core/events.py``, so a
typo (``task_complete``) fails when the config loads instead of silently
awarding nothing. A future feature adds XP by emitting a new event type (added
to the catalog) and adding a rule in config; progression itself doesn't change.

Every completed blueprint task counts, including ``human_handles`` ones done
by someone else: progress is a tick off the employee's checklist, not a reward
for their own effort. A task's ``xp: 0`` opts it out.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from onboarding_agent.models.core.common import StrictModel
from onboarding_agent.models.core.events import EventType


class XpRule(StrictModel):
    event_type: EventType
    xp: int = Field(ge=0)
    description: str = ""


class LevelDef(StrictModel):
    level: int = Field(ge=1)
    min_xp: int = Field(ge=0)
    title: str


class ProgressionConfig(StrictModel):
    xp_rules: list[XpRule] = []
    levels: list[LevelDef] = [LevelDef(level=1, min_xp=0, title="Newcomer")]

    @model_validator(mode="after")
    def _check(self) -> ProgressionConfig:
        event_types = [r.event_type for r in self.xp_rules]
        if len(event_types) != len(set(event_types)):
            raise ValueError("at most one xp_rule per event_type")
        if not self.levels or self.levels[0].level != 1 or self.levels[0].min_xp != 0:
            raise ValueError("levels must start with level 1 at min_xp 0")
        for prev, nxt in zip(self.levels, self.levels[1:]):
            if nxt.level != prev.level + 1 or nxt.min_xp <= prev.min_xp:
                raise ValueError("levels must be consecutive with strictly increasing min_xp")
        return self

    def xp_for(self, event_type: str, override: int | None = None) -> int:
        """XP for one event. ``override`` carries a per-task XP from the blueprint."""
        if override is not None:
            return override
        return next((r.xp for r in self.xp_rules if r.event_type == event_type), 0)

    def level_for(self, total_xp: int) -> LevelDef:
        return [lvl for lvl in self.levels if lvl.min_xp <= total_xp][-1]
