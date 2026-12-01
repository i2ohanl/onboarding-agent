"""The tools offered to the model, built once from config at startup.

update_my_details is left out when the HR adapter can write nothing (no
``writable_fields``, or HR not connected): offering a tool that can only fail
would make the model promise changes it can't make.
"""

from __future__ import annotations

from onboarding_agent.adapters.interfaces.hr import HRProvider
from onboarding_agent.agent.tools.base import Tool
from onboarding_agent.agent.tools.escalate import Escalate
from onboarding_agent.agent.tools.hr import GetLeaveBalance, UpdateMyDetails
from onboarding_agent.agent.tools.plan import CompleteTask, GetMyPlan
from onboarding_agent.agent.tools.policies import SearchPolicies
from onboarding_agent.models.company.company import CompanyConfig


def build_tools(company: CompanyConfig, hr: HRProvider) -> dict[str, Tool]:
    tools: list[Tool] = [SearchPolicies(), GetMyPlan(), CompleteTask(), GetLeaveBalance(), Escalate()]
    if hr.writable_fields:
        tools.append(UpdateMyDetails(hr.writable_fields, company.custom_fields))
    by_name = {t.name: t for t in tools}
    assert len(by_name) == len(tools), "tool names must be unique"
    return by_name
