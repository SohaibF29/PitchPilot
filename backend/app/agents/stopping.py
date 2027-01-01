"""
Stopping mechanism and evaluation rubric for the PitchPilot multi-agent boardroom.

Defines quantitative quality dimensions, budget guards, and diminishing-returns
rules used to deterministically decide when the boardroom iteration loop stops.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class StopReason(StrEnum):
    """Reason the boardroom iteration loop terminated."""

    APPROVED_BY_RUBRIC = "approved_by_rubric"
    MAX_ITERATIONS_REACHED = "max_iterations_reached"
    TOKEN_BUDGET_EXCEEDED = "token_budget_exceeded"
    DIMINISHING_RETURNS = "diminishing_returns"
    NO_REVISION_NEEDED = "no_revision_needed"
    CONTINUE_REVISION = "continue_revision"


# ── Default Stopping Rubric Thresholds ─────────────────────────────────

DEFAULT_MAX_ITERATIONS = 2
DEFAULT_MAX_TOTAL_TOKENS = 40_000
DEFAULT_PASS_THRESHOLD = 4.0      # Weighted average score (1.0 - 5.0) required to pass
DEFAULT_MIN_DIMENSION_SCORE = 3.0 # No single dimension may fall below this to auto-approve
DEFAULT_MIN_IMPROVEMENT = 0.25    # Stop if iteration gain is below this delta (diminishing returns)

# Dimension weights must sum to 1.0
RUBRIC_WEIGHTS: dict[str, float] = {
    "specificity": 0.25,        # Pitch-specific insights vs generic boilerplate
    "evidence_grounding": 0.20, # Market data, competitors, concrete numbers
    "risk_depth": 0.20,         # Critical flaws, vulnerabilities, edge cases
    "actionability": 0.20,      # Clear, prioritized next steps & recommendations
    "coherence": 0.15,          # Consistency across all agent outputs
}


@dataclass
class RubricEvaluation:
    """Structured rubric evaluation produced by the Moderator Review agent."""

    decision: str = "APPROVED"  # "APPROVED" or "REVISE"
    scores: dict[str, float] = field(default_factory=dict)
    weighted_score: float = 0.0
    weakest_dimensions: list[str] = field(default_factory=list)
    reason: str = ""
    revision_instructions: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize evaluation for state/logging."""
        return {
            "decision": self.decision,
            "scores": self.scores,
            "weighted_score": round(self.weighted_score, 2),
            "weakest_dimensions": self.weakest_dimensions,
            "reason": self.reason,
            "revision_instructions": self.revision_instructions,
        }


def compute_weighted_score(scores: dict[str, float]) -> float:
    """Compute the weighted average rubric score clamped to [1.0, 5.0]."""
    if not scores:
        return 0.0

    total_weight = 0.0
    weighted_sum = 0.0
    for dim, weight in RUBRIC_WEIGHTS.items():
        if dim in scores:
            val = max(1.0, min(5.0, float(scores[dim])))
            weighted_sum += val * weight
            total_weight += weight

    if total_weight == 0.0:
        return 0.0
    return round(weighted_sum / total_weight, 2)


def parse_rubric_evaluation(raw_output: str) -> RubricEvaluation:
    """
    Parse a Moderator Review response into a RubricEvaluation.

    Supports structured JSON output (preferred) and falls back cleanly to
    plain-text `DECISION: APPROVED` / `DECISION: REVISE` responses.
    """
    cleaned = raw_output.strip()
    # Strip optional markdown code fences
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    json_candidate = fence_match.group(1) if fence_match else None
    if not json_candidate and cleaned.startswith("{") and cleaned.endswith("}"):
        json_candidate = cleaned

    if json_candidate:
        try:
            data = json.loads(json_candidate)
            raw_scores = data.get("scores", {}) if isinstance(data.get("scores"), dict) else {}
            scores: dict[str, float] = {}
            for dim in RUBRIC_WEIGHTS:
                if dim in raw_scores:
                    try:
                        scores[dim] = max(1.0, min(5.0, float(raw_scores[dim])))
                    except (TypeError, ValueError):
                        pass

            decision = str(data.get("decision", "APPROVED")).strip().upper()
            if decision not in ("APPROVED", "REVISE"):
                decision = "REVISE" if "REVISE" in decision else "APPROVED"

            weighted = compute_weighted_score(scores)
            weakest = [
                dim for dim, val in sorted(scores.items(), key=lambda kv: kv[1])
                if val < DEFAULT_MIN_DIMENSION_SCORE
            ]
            if not weakest and scores:
                weakest = [min(scores, key=scores.get)]  # type: ignore[arg-type]

            return RubricEvaluation(
                decision=decision,
                scores=scores,
                weighted_score=weighted,
                weakest_dimensions=weakest,
                reason=str(data.get("reason", "")).strip(),
                revision_instructions=str(data.get("revision_instructions", "")).strip(),
            )
        except json.JSONDecodeError:
            pass

    # Fallback: plain-text DECISION: REVISE / APPROVED
    is_revise = "DECISION: REVISE" in cleaned.upper()
    reason_match = re.search(r"REASON:\s*(.+)", cleaned, re.IGNORECASE | re.DOTALL)
    reason = reason_match.group(1).strip() if reason_match else cleaned
    return RubricEvaluation(
        decision="REVISE" if is_revise else "APPROVED",
        scores={},
        weighted_score=0.0,
        weakest_dimensions=[],
        reason=reason,
        revision_instructions=reason if is_revise else "",
    )


def evaluate_stopping_condition(
    *,
    iteration_count: int,
    total_tokens: int,
    evaluation: RubricEvaluation,
    rubric_history: list[dict[str, Any]] | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
    pass_threshold: float = DEFAULT_PASS_THRESHOLD,
    min_dimension_score: float = DEFAULT_MIN_DIMENSION_SCORE,
    min_improvement: float = DEFAULT_MIN_IMPROVEMENT,
) -> tuple[bool, StopReason, str]:
    """
    Evaluate whether the boardroom loop should stop.

    Returns:
        (should_stop, stop_reason, human_readable_explanation)
    """
    # 1. Hard guard: max iterations
    if iteration_count >= max_iterations:
        return (
            True,
            StopReason.MAX_ITERATIONS_REACHED,
            f"Reached maximum allowed iterations ({iteration_count}/{max_iterations}).",
        )

    # 2. Hard guard: token budget
    if total_tokens >= max_total_tokens:
        return (
            True,
            StopReason.TOKEN_BUDGET_EXCEEDED,
            f"Token budget exceeded ({total_tokens:,}/{max_total_tokens:,} tokens).",
        )

    # 3. Quality rubric gate (auto-approve if scores meet threshold)
    if evaluation.scores:
        all_dims_pass = all(v >= min_dimension_score for v in evaluation.scores.values())
        if evaluation.weighted_score >= pass_threshold and all_dims_pass:
            return (
                True,
                StopReason.APPROVED_BY_RUBRIC,
                (
                    f"Passed quality rubric with weighted score {evaluation.weighted_score:.2f}/5.0 "
                    f"(threshold {pass_threshold:.1f}, min dimension {min_dimension_score:.1f})."
                ),
            )

    # 4. Diminishing-returns guard (compare against previous iteration's weighted score)
    history = rubric_history or []
    if len(history) >= 1 and evaluation.weighted_score > 0:
        prev_score = float(history[-1].get("weighted_score", 0.0) or 0.0)
        if prev_score > 0:
            delta = evaluation.weighted_score - prev_score
            if delta < min_improvement:
                return (
                    True,
                    StopReason.DIMINISHING_RETURNS,
                    (
                        f"Stopping due to diminishing returns: score improved by only {delta:+.2f} "
                        f"({prev_score:.2f} -> {evaluation.weighted_score:.2f}, min delta {min_improvement:.2f})."
                    ),
                )

    # 5. Explicit decision check
    if evaluation.decision != "REVISE":
        return (
            True,
            StopReason.NO_REVISION_NEEDED,
            "Moderator approved the compiled boardroom reports.",
        )

    # Otherwise, continue for another targeted revision round
    weak_list = ", ".join(evaluation.weakest_dimensions) if evaluation.weakest_dimensions else "general depth"
    return (
        False,
        StopReason.CONTINUE_REVISION,
        f"Revision requested (iteration {iteration_count}/{max_iterations}). Focus areas: {weak_list}.",
    )


def should_continue_boardroom(state: dict[str, Any]) -> str:
    """
    LangGraph conditional edge function returning 'market_analyst' or '__end__'.

    Uses `stop_reason` computed by `moderator_review_node` when available,
    falling back to deterministic evaluation over state fields.
    """
    stop_reason = state.get("stop_reason", "")
    if stop_reason == StopReason.CONTINUE_REVISION:
        return "market_analyst"
    if stop_reason:
        return "__end__"

    # Fallback when called without precomputed stop_reason
    iters = int(state.get("iteration_count", 0) or 0)
    total_tokens = int(state.get("total_tokens", 0) or 0)
    review_text = str(state.get("moderator_review", ""))
    evaluation = parse_rubric_evaluation(review_text)
    should_stop, _, _ = evaluate_stopping_condition(
        iteration_count=iters,
        total_tokens=total_tokens,
        evaluation=evaluation,
        rubric_history=state.get("rubric_history", []),
    )
    return "__end__" if should_stop else "market_analyst"


def format_rubric_markdown(
    evaluation: RubricEvaluation,
    should_stop: bool,
    stop_reason: StopReason,
    stop_explanation: str,
) -> str:
    """Render a clean markdown summary of the rubric evaluation for the UI and PDF."""
    lines = [
        f"### Decision: {evaluation.decision}",
        f"**Stop Status:** {'STOPPED' if should_stop else 'REVISING'} (`{stop_reason}`)",
        f"**Summary:** {stop_explanation}",
        "",
    ]

    if evaluation.scores:
        lines.append("#### Quality Rubric Scores")
        lines.append("| Dimension | Score | Weight |")
        lines.append("| :--- | :---: | :---: |")
        for dim, weight in RUBRIC_WEIGHTS.items():
            score = evaluation.scores.get(dim)
            if score is not None:
                label = dim.replace("_", " ").title()
                lines.append(f"| {label} | {score:.1f} / 5.0 | {int(weight * 100)}% |")
        lines.append(f"| **Weighted Overall** | **{evaluation.weighted_score:.2f} / 5.0** | **100%** |")
        lines.append("")

    if evaluation.reason:
        lines.append("#### Rationale")
        lines.append(evaluation.reason)
        lines.append("")

    if not should_stop and evaluation.revision_instructions:
        lines.append("#### Targeted Revision Instructions")
        lines.append(evaluation.revision_instructions)

    return "\n".join(lines).strip()
