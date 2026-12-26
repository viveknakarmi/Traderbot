from __future__ import annotations

from enum import StrEnum


class ProposalState(StrEnum):
    RESEARCHED = "RESEARCHED"
    RISK_VALIDATED = "RISK_VALIDATED"
    DEBATED = "DEBATED"
    ALLOCATED = "ALLOCATED"
    FINAL_RISK_APPROVED = "FINAL_RISK_APPROVED"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


ALLOWED_TRANSITIONS: dict[ProposalState, set[ProposalState]] = {
    ProposalState.RESEARCHED: {ProposalState.RISK_VALIDATED, ProposalState.REJECTED},
    ProposalState.RISK_VALIDATED: {ProposalState.DEBATED, ProposalState.REJECTED},
    ProposalState.DEBATED: {ProposalState.ALLOCATED, ProposalState.REJECTED},
    ProposalState.ALLOCATED: {ProposalState.FINAL_RISK_APPROVED, ProposalState.REJECTED},
    ProposalState.FINAL_RISK_APPROVED: {ProposalState.EXECUTING, ProposalState.REJECTED, ProposalState.CANCELLED},
    ProposalState.EXECUTING: {ProposalState.COMPLETED, ProposalState.FAILED, ProposalState.CANCELLED},
    ProposalState.COMPLETED: set(),
    ProposalState.REJECTED: set(),
    ProposalState.FAILED: set(),
    ProposalState.CANCELLED: set(),
}


class InvalidStateTransitionError(ValueError):
    """Raised when an agent attempts to skip a required pipeline stage."""


def transition_proposal_state(current_state: str, target_state: ProposalState) -> ProposalState:
    current = ProposalState(current_state)
    allowed = ALLOWED_TRANSITIONS.get(current, set())
    if target_state not in allowed:
        raise InvalidStateTransitionError(
            f"Illegal proposal state transition: {current.value} -> {target_state.value}. "
            f"Allowed next states: {[s.value for s in allowed]}"
        )
    return target_state
