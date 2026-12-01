"""escalate: email a question the policies don't answer to the company's escalation contact.

Sent only after the employee confirms the exact email (decided planning the
agent core): it shares their question outside the conversation. When it can't
be sent (email isn't connected in v1, or it's down), the reply adds HR's
``escalation.manual_contact`` text, so the employee always has a way forward.
"""

from __future__ import annotations

from pydantic import Field

from onboarding_agent.adapters.base import ActionResult, ActionStatus, AdapterError
from onboarding_agent.adapters.interfaces.email import EmailMessage
from onboarding_agent.agent.tools.base import ConfirmedTool, Proposal, ToolContext, ToolInput
from onboarding_agent.models.agent.events import ConfirmationDetail


class EscalateInput(ToolInput):
    subject: str = Field(min_length=1, max_length=120, description="Short subject line for the email")
    summary: str = Field(
        min_length=1, max_length=2000,
        description="The employee's question in their own terms, with what you already checked",
    )


class Escalate(ConfirmedTool):
    name = "escalate"
    description = (
        "Email the employee's question to the company's escalation contact, when the policies don't "
        "answer it or a rule says to escalate. The employee sees the email and confirms before it's sent."
    )

    @property
    def input_model(self) -> type[EscalateInput]:
        return EscalateInput

    async def propose(self, args: EscalateInput, ctx: ToolContext) -> Proposal:
        contact = ctx.company.escalation
        return Proposal(
            summary=f"I'll email the {contact.name} about \"{args.subject}\". OK?",
            details=(
                ConfirmationDetail(label="To", value=f"{contact.name} ({contact.email})"),
                ConfirmationDetail(label="Subject", value=args.subject),
                ConfirmationDetail(label="Message", value=_body(args, ctx)),
            ),
            recipient=contact.name,
        )

    async def execute(self, args: EscalateInput, ctx: ToolContext) -> ActionResult:
        contact = ctx.company.escalation
        message = EmailMessage(to=[contact.email], subject=args.subject, body=_body(args, ctx))
        try:
            result = await ctx.email.send_email(message)
        except AdapterError:
            result = ActionResult.failed("I couldn't reach the email system.", retryable=True)
        if result.ok:
            note = f" {contact.note}" if contact.note else ""
            return ActionResult.completed(f"I've sent your question to the {contact.name}.{note}", **result.data)
        return _with_fallback(result, contact.how_to_reach)


def _body(args: EscalateInput, ctx: ToolContext) -> str:
    employee = ctx.employee
    sender = f"{employee.name} ({employee.email})" if employee.email else employee.name
    return f"{args.summary}\n\nSent for {sender} by their onboarding assistant."


def _with_fallback(result: ActionResult, how_to_reach: str) -> ActionResult:
    message = f"{result.message} {how_to_reach}"
    if result.status is ActionStatus.FAILED and result.retryable:
        message += " I can also try sending it again later."
    return result.model_copy(update={"message": message})
