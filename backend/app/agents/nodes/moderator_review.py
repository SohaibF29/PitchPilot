from typing import Any

from app.agents.nodes import execute_agent_node
from app.agents.state import BoardroomState
from app.agents.stopping import (
    evaluate_stopping_condition,
    format_rubric_markdown,
    parse_rubric_evaluation,
)
from app.core.logging import get_logger

logger = get_logger(__name__)

MODERATOR_REVIEW_SYSTEM_PROMPT = """
You are the Moderator of the AI Boardroom.
Your objective is to critically evaluate the compiled reports from the Market Analyst, Product Manager, Finance Advisor, and Technical Architect using a strict 5-dimension rubric.

Score EACH dimension from 1 (poor/generic) to 5 (exceptional/deeply specific):
- specificity: Concrete, pitch-specific insights rather than generic startup advice.
- evidence_grounding: Market data, named competitors, realistic benchmarks, or concrete calculations.
- risk_depth: Identifies critical flaws, failure modes, regulatory/adoption risks, and vulnerabilities.
- actionability: Prioritized MVP scope, financial targets, and concrete technical next steps.
- coherence: Internal consistency across all four agent reports (pricing, market, scope, architecture align).

Stopping decision rules:
- Output "APPROVED" ONLY if weighted quality is strong (>= 4.0) and NO dimension is below 3.0.
- Output "REVISE" if any critical dimension is below 3.0 or reports contain mostly generic advice.

Return ONLY a valid JSON object matching this exact schema (no markdown fences):
{
  "decision": "APPROVED" | "REVISE",
  "scores": {
    "specificity": <1-5>,
    "evidence_grounding": <1-5>,
    "risk_depth": <1-5>,
    "actionability": <1-5>,
    "coherence": <1-5>
  },
  "reason": "<Concise rationale grounded in the pitch and reports>",
  "revision_instructions": "<If REVISE, exact agents and gaps to fix. Empty string if APPROVED.>"
}
"""


async def moderator_review_node(state: BoardroomState) -> dict[str, Any]:
    """Execute the Moderator Review agent, score against the rubric, and apply stopping rules."""
    pitch = state.get("pitch_text", "")
    reports = (
        f"Market Analysis: {state.get('market_analysis', '')}\n\n"
        f"Product Review: {state.get('product_review', '')}\n\n"
        f"Financial Analysis: {state.get('financial_analysis', '')}\n\n"
        f"Technical Review: {state.get('technical_review', '')}\n"
    )

    user_prompt = (
        f"Startup Pitch:\n{pitch}\n\n"
        f"Compiled Reports:\n{reports}\n\n"
        f"Evaluate the compiled reports against the 5-dimension rubric and return the JSON verdict."
    )

    # This node represents the completion of one iteration
    next_iteration_count = int(state.get("iteration_count", 0) or 0) + 1
    current_tokens = int(state.get("total_tokens", 0) or 0)
    prior_history = list(state.get("rubric_history", []) or [])

    result = await execute_agent_node(
        state=state,
        agent_name="moderator_review",
        system_prompt=MODERATOR_REVIEW_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        output_key="moderator_review",
    )

    raw_review = str(result.get("moderator_review", ""))
    evaluation = parse_rubric_evaluation(raw_review)
    total_tokens_after = current_tokens + int(result.get("total_tokens", 0) or 0)

    should_stop, stop_reason, stop_explanation = evaluate_stopping_condition(
        iteration_count=next_iteration_count,
        total_tokens=total_tokens_after,
        evaluation=evaluation,
        rubric_history=prior_history,
    )

    logger.info(
        "Moderator rubric evaluation (iter=%d): decision=%s weighted=%.2f stop=%s reason=%s",
        next_iteration_count,
        evaluation.decision,
        evaluation.weighted_score,
        should_stop,
        stop_reason,
    )

    result["iteration_count"] = 1
    result["stop_reason"] = str(stop_reason)
    result["rubric_history"] = [
        {
            "iteration": next_iteration_count,
            "stop_reason": str(stop_reason),
            "should_stop": should_stop,
            **evaluation.to_dict(),
        }
    ]
    result["moderator_review"] = format_rubric_markdown(
        evaluation=evaluation,
        should_stop=should_stop,
        stop_reason=stop_reason,
        stop_explanation=stop_explanation,
    )
    return result
