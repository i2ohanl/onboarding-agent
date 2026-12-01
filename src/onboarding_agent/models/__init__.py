"""Domain and configuration models (component 1)."""

from onboarding_agent.models.attributes import STANDARD_ATTRIBUTES, CustomFieldDef, validate_conditions
from onboarding_agent.models.blueprint import Blueprint, BlueprintTask, ConnectorAction, TaskMode
from onboarding_agent.models.common import Conditions, DataOwner
from onboarding_agent.models.company import (
    CompanyConfig, ConnectorConfig, EmbeddingConfig, EscalationContact, LLMConfig,
)
from onboarding_agent.models.employee import Employee, coerce_custom_fields, validate_custom_fields
from onboarding_agent.models.memory import MemoryItem, UserMemory
from onboarding_agent.models.persona import (
    EffectivePersona, Persona, PersonaLimits, PersonaOverrides, resolve_persona, validate_overrides,
)
from onboarding_agent.models.policy import PolicyChunk, PolicyDocument, PolicyHit, PolicyUpload
from onboarding_agent.models.progression import LevelDef, ProgressionConfig, XpRule

__all__ = [
    "Blueprint", "BlueprintTask", "CompanyConfig", "Conditions", "ConnectorAction",
    "ConnectorConfig", "CustomFieldDef", "DataOwner", "EmbeddingConfig", "Employee", "EscalationContact", "LLMConfig",
    "LevelDef", "MemoryItem", "EffectivePersona", "Persona", "PersonaLimits", "PersonaOverrides", "PolicyChunk", "PolicyDocument", "PolicyHit", "PolicyUpload",
    "ProgressionConfig", "TaskMode", "UserMemory", "XpRule",
    "coerce_custom_fields", "resolve_persona", "validate_overrides", "validate_conditions", "validate_custom_fields", "STANDARD_ATTRIBUTES",
]
