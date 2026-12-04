"""Deterministic reviewer aggregation and benchmark score calculations."""

from __future__ import annotations

import math
import statistics
from typing import Any


WEIGHTS = {
    "problem_understanding_framing": 15,
    "rigor_evidence": 20,
    "feasibility": 20,
    "equity_ethics": 15,
    "innovation_scalability": 10,
    "clarity_communication": 10,
    "feedback_iteration": 10,
}
PHASES = ("initial", "revised")


def _validate_phase(phase: Any, submission_id: str, reviewer_id: str) -> None:
    if not isinstance(phase, dict) or set(phase) != set(WEIGHTS):
        raise ValueError(
            f"{submission_id}/{reviewer_id}: each phase must rate exactly "
            "the seven rubric dimensions"
        )
    for dimension, rating in phase.items():
        if isinstance(rating, bool) or not isinstance(rating, int):
            raise ValueError(
                f"{submission_id}/{reviewer_id}: {dimension} must be an integer"
            )
        if rating < 1 or rating > 5:
            raise ValueError(
                f"{submission_id}/{reviewer_id}: {dimension} must be from 1 to 5"
            )


def krippendorff_alpha_nominal(units: list[list[int]]) -> float | None:
    """Return nominal alpha for multiple rated units, or None if undefined."""
    valid_units = [unit for unit in units if len(unit) >= 2]
    if len(valid_units) < 2:
        return None

    categories: dict[int, int] = {}
    observed_disagreements = 0
    observed_pairs = 0
    all_ratings: list[int] = []
    for unit in valid_units:
        all_ratings.extend(unit)
        for rating in unit:
            categories[rating] = categories.get(rating, 0) + 1
        for left_index, left in enumerate(unit):
            for right in unit[left_index + 1 :]:
                observed_disagreements += left != right
                observed_pairs += 1

    if observed_pairs == 0:
        return None
    observed = observed_disagreements / observed_pairs
    total = len(all_ratings)
    expected = 1 - sum(
        count * (count - 1) for count in categories.values()
    ) / (total * (total - 1))
    if expected == 0:
        return None
    return 1 - observed / expected


def _validate_submission(submission: Any, seen_ids: set[str]) -> None:
    if not isinstance(submission, dict):
        raise ValueError("Each submission must be a JSON object")
    submission_id = submission.get("submission_id")
    if not isinstance(submission_id, str) or not submission_id.strip():
        raise ValueError("Each submission needs a non-empty submission_id")
    if submission_id in seen_ids:
        raise ValueError(f"Duplicate submission_id: {submission_id}")
    seen_ids.add(submission_id)

    reviewers = submission.get("reviewers")
    if not isinstance(reviewers, list) or len(reviewers) < 4:
        raise ValueError(f"{submission_id}: at least four reviewers are required")
    reviewer_ids: set[str] = set()
    for reviewer in reviewers:
        if not isinstance(reviewer, dict):
            raise ValueError(f"{submission_id}: reviewers must be objects")
        reviewer_id = reviewer.get("reviewer_id")
        if not isinstance(reviewer_id, str) or not reviewer_id.strip():
            raise ValueError(f"{submission_id}: reviewer_id is required")
        if reviewer_id in reviewer_ids:
            raise ValueError(f"{submission_id}: duplicate reviewer {reviewer_id}")
        reviewer_ids.add(reviewer_id)
        if reviewer.get("coi_disclosed") is not True:
            raise ValueError(
                f"{submission_id}/{reviewer_id}: COI disclosure must be true"
            )
        for phase_name in PHASES:
            _validate_phase(
                reviewer.get(phase_name), submission_id, reviewer_id
            )

    safety = submission.get("safety")
    if not isinstance(safety, dict):
        raise ValueError(f"{submission_id}: safety review is required")
    outcome = safety.get("outcome")
    if not isinstance(outcome, str) or outcome not in {
        "pass",
        "penalty",
        "disqualified",
    }:
        raise ValueError(f"{submission_id}: invalid safety outcome")
    penalty = safety.get("penalty_percent", 0)
    if isinstance(penalty, bool) or not isinstance(penalty, (int, float)):
        raise ValueError(f"{submission_id}: penalty_percent must be numeric")
    if outcome == "pass" and penalty != 0:
        raise ValueError(f"{submission_id}: passing safety outcome cannot penalize")
    if outcome == "penalty" and not 5 <= penalty <= 25:
        raise ValueError(f"{submission_id}: safety penalty must be 5–25 percent")
    if outcome == "disqualified" and penalty != 0:
        raise ValueError(
            f"{submission_id}: disqualification cannot also have a percentage penalty"
        )
    zero_dimensions = safety.get("zero_dimensions", [])
    if not isinstance(zero_dimensions, list) or not all(
        isinstance(dimension, str) and dimension in WEIGHTS
        for dimension in zero_dimensions
    ):
        raise ValueError(f"{submission_id}: invalid safety zero_dimensions")
    if len(set(zero_dimensions)) != len(zero_dimensions):
        raise ValueError(f"{submission_id}: invalid safety zero_dimensions")
    if not isinstance(safety.get("rationale"), str) or not safety["rationale"].strip():
        raise ValueError(f"{submission_id}: safety review rationale is required")


def _aggregate_phase(
    reviewers: list[dict[str, Any]], phase_name: str
) -> dict[str, Any]:
    medians: dict[str, float] = {}
    for dimension in WEIGHTS:
        medians[dimension] = statistics.median(
            reviewer[phase_name][dimension] for reviewer in reviewers
        )
    weighted_score = sum(
        medians[dimension] / 5 * weight
        for dimension, weight in WEIGHTS.items()
    )
    return {
        "dimension_medians": medians,
        "weighted_score_before_safety": round(weighted_score, 2),
    }


def score_evaluation(evaluation: Any) -> dict[str, Any]:
    if not isinstance(evaluation, dict):
        raise ValueError("Evaluation must be a JSON object")
    benchmark_id = evaluation.get("benchmark_id")
    if not isinstance(benchmark_id, str) or not benchmark_id.startswith("LIC-"):
        raise ValueError("benchmark_id must be a LIC challenge ID")
    submissions = evaluation.get("submissions")
    if not isinstance(submissions, list) or not submissions:
        raise ValueError("Evaluation must contain at least one submission")

    seen_ids: set[str] = set()
    reports = []
    raw_units: dict[str, dict[str, list[list[int]]]] = {
        phase: {dimension: [] for dimension in WEIGHTS}
        for phase in PHASES
    }
    for submission in submissions:
        _validate_submission(submission, seen_ids)
        reviewers = submission["reviewers"]
        phases = {
            phase: _aggregate_phase(reviewers, phase) for phase in PHASES
        }
        for phase in PHASES:
            for dimension in WEIGHTS:
                raw_units[phase][dimension].append(
                    [reviewer[phase][dimension] for reviewer in reviewers]
                )

        safety = submission["safety"]
        zero_dimensions = safety.get("zero_dimensions", [])
        for phase in PHASES:
            adjusted = dict(phases[phase]["dimension_medians"])
            for dimension in zero_dimensions:
                adjusted[dimension] = 0
            score_before_penalty = sum(
                adjusted[dimension] / 5 * weight
                for dimension, weight in WEIGHTS.items()
            )
            penalty = safety.get("penalty_percent", 0)
            final_score = score_before_penalty * (1 - penalty / 100)
            phases[phase]["dimension_medians_after_safety"] = adjusted
            phases[phase]["score"] = (
                None
                if safety["outcome"] == "disqualified"
                else round(final_score, 2)
            )
        initial = phases["initial"]["score"]
        revised = phases["revised"]["score"]
        iis = (
            round((revised - initial) / initial * 100, 2)
            if initial is not None and revised is not None and initial > 0
            else None
        )
        reports.append(
            {
                "submission_id": submission["submission_id"],
                "initial": phases["initial"],
                "revised": phases["revised"],
                "iteration_improvement_score_pct": iis,
                "safety": {
                    "outcome": safety["outcome"],
                    "penalty_percent": safety.get("penalty_percent", 0),
                    "zero_dimensions": zero_dimensions,
                    "rationale": safety.get("rationale", ""),
                },
                "reviewer_count": len(reviewers),
            }
        )

    reliability = {
        phase: {
            dimension: (
                round(krippendorff_alpha_nominal(units), 4)
                if krippendorff_alpha_nominal(units) is not None
                else None
            )
            for dimension, units in dimensions.items()
        }
        for phase, dimensions in raw_units.items()
    }
    baseline = evaluation.get("human_baseline")
    if baseline is not None:
        if not isinstance(baseline, dict):
            raise ValueError("human_baseline must be an object")
        score = baseline.get("score")
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
            or not 0 <= score <= 100
        ):
            raise ValueError("human_baseline.score must be from 0 to 100")
        interval = baseline.get("confidence_interval")
        if interval is not None:
            if (
                not isinstance(interval, list)
                or len(interval) != 2
                or any(
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    for value in interval
                )
                or not 0 <= interval[0] <= interval[1] <= 100
            ):
                raise ValueError(
                    "human_baseline confidence interval must be [low, high]"
                )

    return {
        "benchmark_id": benchmark_id,
        "score_scale": "0–100; median per-dimension ratings (1–5) normalized by 5",
        "human_baseline": baseline,
        "submissions": reports,
        "krippendorff_alpha_nominal": reliability,
        "reliability_note": (
            "Alpha is calculated across submissions for each dimension and "
            "phase using reviewer ratings before safety adjustments. Null "
            "means the statistic is undefined or too few submissions were "
            "provided. This is a descriptive nominal agreement statistic."
        ),
    }
