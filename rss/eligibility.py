from datetime import datetime

from . import models as m
from .selection import scope_problem


def eligibility_states(
    context: m.SearchContext, at: datetime,
) -> dict[tuple[str, str], bool | None]:
    """Resolve each potentially applicable condition at the given moment."""
    states: dict[tuple[str, str], bool | None] = {}
    for evidence in context.discount_eligibility:
        if isinstance(evidence.effective_from, str) and at < datetime.fromisoformat(evidence.effective_from):
            continue
        if isinstance(evidence.effective_to, str) and at >= datetime.fromisoformat(evidence.effective_to):
            continue

        problem = scope_problem(evidence.scope, context.scope)
        if problem == "different_context":
            continue

        key = (evidence.condition.kind, evidence.condition.key)
        satisfied = m.value_of(evidence.satisfied) if problem is None else None
        # An unknown or disagreeing record keeps the condition unresolved.
        if key in states and states[key] != satisfied:
            satisfied = None
        states[key] = satisfied
    return states


def condition_satisfaction(context: m.SearchContext, condition: m.DiscountCondition, at: datetime) -> bool | None:
    return eligibility_states(context, at).get((condition.kind, condition.key))
