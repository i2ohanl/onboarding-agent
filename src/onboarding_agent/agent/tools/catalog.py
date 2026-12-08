"""The tools offered to the model, built once at startup.

``TOOLS`` lists every tool there is, so this file shows everything the model
can ever do: worth having in one place when reviewing what the agent may do.
Whether a tool is offered is the tool's own decision (``Tool.from_setup``), so
adding a tool is one line here and no logic.

Tools are listed by hand rather than found automatically (a decorator, or
scanning the folder): otherwise a tool would exist because a module happened to
be imported. A test checks that no tool class is missing from the list.
"""

from __future__ import annotations

from onboarding_agent.agent.tools.base import Tool, ToolSetup
from onboarding_agent.agent.tools.escalate import Escalate
from onboarding_agent.agent.tools.hr import GetLeaveBalance, UpdateMyDetails
from onboarding_agent.agent.tools.plan import CompleteTask, GetMyPlan
from onboarding_agent.agent.tools.policies import SearchPolicies
from onboarding_agent.agent.tools.service_desk import GetMyRequests, RaiseServiceRequest

TOOLS: tuple[type[Tool], ...] = (
    SearchPolicies,
    GetMyPlan,
    CompleteTask,
    GetLeaveBalance,
    UpdateMyDetails,
    Escalate,
    GetMyRequests,
    RaiseServiceRequest,
)


def build_tools(setup: ToolSetup) -> dict[str, Tool]:
    tools = [t for t in (cls.from_setup(setup) for cls in TOOLS) if t is not None]
    by_name = {t.name: t for t in tools}
    if len(by_name) != len(tools):
        raise ValueError("two tools share a name; the model couldn't tell them apart")
    return by_name
