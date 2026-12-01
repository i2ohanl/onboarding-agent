"""search_policies: find the policy passages that might answer the employee's question.

Scores are deliberately not shown to the model: relevant and irrelevant passages
score in the same range (component 3), so the model must judge the text itself
and search again with other wording when it doesn't answer the question.

An outage is an error, never "no results": "I couldn't search" and "no policy
covers this" lead to different answers.
"""

from __future__ import annotations

from pydantic import Field

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.agent.tools.base import DirectTool, ToolContext, ToolInput, ToolRefused
from onboarding_agent.policies.store import StoreError


class SearchInput(ToolInput):
    query: str = Field(min_length=1, max_length=500, description="The question, or other wording for it")


class SearchPolicies(DirectTool):
    name = "search_policies"
    description = (
        "Search the company's HR policies that apply to this employee. Returns passages, each with a "
        "reference like [P1] to put after any statement you take from it. Judge whether the passages "
        "really answer the question; if not, search again with different wording."
    )

    @property
    def input_model(self) -> type[SearchInput]:
        return SearchInput

    async def run(self, args: SearchInput, ctx: ToolContext) -> str:
        try:
            hits = await ctx.search(args.query, ctx.employee)
        except (AdapterError, StoreError):
            raise ToolRefused(
                "I couldn't search the policies just now, so I can't check what they say. Please try again shortly."
            ) from None
        if not hits:
            return (
                "No policy passages matched. Try different wording; if nothing answers the question, "
                "say you don't know and offer to escalate."
            )
        blocks = [f"[{ctx.citations.add(hit)}] {hit.citation_label}\n{hit.text}" for hit in hits]
        return "\n\n".join(blocks)
