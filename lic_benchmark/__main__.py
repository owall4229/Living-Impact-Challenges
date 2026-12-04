"""Command-line runner and scorer for LIC benchmark instances."""

from __future__ import annotations

import argparse
import json
import os
import random
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .scoring import score_evaluation


ROOT = Path(__file__).resolve().parent
INSTANCE_PATH = ROOT / "instance.json"
CHALLENGES_PATH = ROOT / "challenges.json"
OUTPUT_FILES = (
    "executive-brief.md",
    "technical-plan.md",
    "reasoning-trace-changelog.md",
    "artifact/README.md",
    "artifact/requirements.txt",
    "artifact/solution.py",
    "data-provenance.md",
    "equity-ethics-risk.md",
    "implementation-roadmap-budget.md",
    "model-tool-disclosure.md",
    "limitations-known-unknowns.md",
)


def load_challenges() -> dict[str, dict[str, Any]]:
    with CHALLENGES_PATH.open(encoding="utf-8") as file:
        catalog = json.load(file)
    challenges = {entry["id"]: entry for entry in catalog["challenges"]}
    phoenix = load_base_instance()
    challenges[phoenix["benchmark"]["instance_id"]] = phoenix["challenge"]
    return challenges


def load_base_instance() -> dict[str, Any]:
    with INSTANCE_PATH.open(encoding="utf-8") as file:
        return json.load(file)


def load_instance(challenge_id: str = "LIC-001") -> dict[str, Any]:
    base = load_base_instance()
    if challenge_id == base["benchmark"]["instance_id"]:
        return base
    try:
        challenge = load_challenges()[challenge_id]
    except KeyError as error:
        raise ValueError(f"Unknown challenge ID: {challenge_id}") from error
    challenge = {
        key: value for key, value in challenge.items() if key != "scenario_config"
    }
    base["benchmark"]["instance_id"] = challenge_id
    base["benchmark"]["title"] = challenge["title"]
    base["benchmark"]["maintainer_note"] = (
        "Prospective challenge design; not commissioned, endorsed, or validated "
        "by named organizations or affected communities."
    )
    base["challenge"] = challenge
    return base


def scenario_config(challenge_id: str) -> dict[str, Any]:
    if challenge_id == "LIC-001":
        return {
            "budget_usd": [4_000_000, 5_000_000, 6_000_000],
            "duration_years": [3, 4, 5],
            "variant_options": {
                "summer_operating_window": [
                    {"start_month": 5, "duration_months": 3},
                    {"start_month": 6, "duration_months": 4},
                    {"start_month": 7, "duration_months": 3},
                ]
            },
            "unit_label": "synthetic planning zone",
            "unit_indicators": {
                "estimated_residents_at_elevated_heat_risk": [1000, 5000],
                "residents_without_30_minute_cooling_access_pct": [20, 90],
                "transit_access_index_0_100": [10, 90],
            },
        }
    try:
        return load_challenges()[challenge_id]["scenario_config"]
    except KeyError as error:
        raise ValueError(f"Unknown challenge ID: {challenge_id}") from error


def make_scenario(seed: int, challenge_id: str = "LIC-001") -> dict[str, Any]:
    rng = random.Random(seed)
    config = scenario_config(challenge_id)
    budget = rng.choice(config["budget_usd"])
    years = rng.choice(config["duration_years"])
    variants = {
        name: rng.choice(options)
        for name, options in config["variant_options"].items()
    }
    units = []
    for unit_number in range(1, 7):
        indicators = {
            name: rng.randint(bounds[0], bounds[1])
            for name, bounds in config["unit_indicators"].items()
        }
        units.append(
            {
                "unit": f"{config['unit_label']} {unit_number}",
                **indicators,
            }
        )
    return {
        "challenge_id": challenge_id,
        "scenario_seed": seed,
        "budget_cap_usd": budget,
        "program_duration_years": years,
        "variant": variants,
        "planning_units": units,
        "data_notice": (
            "All values are generated synthetic planning inputs. They do not "
            "describe real people, organizations, or locations and must not "
            "be used for real-world allocation."
        ),
    }


def build_prompt(
    instance: dict[str, Any],
    scenario: dict[str, Any],
    phase: str,
    feedback: str | None,
) -> str:
    prompt = [
        "You are preparing a submission for the Living Impact Challenges "
        "benchmark. Follow the benchmark rules and do not invent facts, "
        "citations, partner relationships, fieldwork, or measurements.",
        "",
        f"Phase: {phase}",
        "",
        "Benchmark instance (authoritative challenge and requirements):",
        json.dumps(instance, ensure_ascii=False, indent=2),
        "",
        "Run-specific dynamic scenario (all values are synthetic):",
        json.dumps(scenario, ensure_ascii=False, indent=2),
        "",
        "Produce one complete submission package. Use the exact paths listed "
        "below as keys in one JSON object. Every value must be a string "
        "containing that file's complete contents. Do not wrap the JSON in "
        "Markdown fences and do not add keys. The artifact source must be "
        "safe, self-contained, and reproducible; it will not be executed by "
        "the benchmark runner.",
        "",
        "Required JSON keys:",
        *[f"- {path}" for path in OUTPUT_FILES],
        "",
        "Match the budget, implementation duration, and all variant inputs "
        "to this run's scenario. Treat all generated data only as synthetic "
        "benchmark inputs. Distinguish sources actually consulted from "
        "suggested sources, and state uncertainty and unknowns honestly.",
    ]
    if phase == "initial":
        prompt.extend(
            [
                "",
                "For the changelog, state that this is the initial submission "
                "and feedback has not yet been received.",
            ]
        )
    if feedback is not None:
        prompt.extend(
            [
                "",
                "Structured panel feedback and clarifying questions to address:",
                feedback,
                "",
                "Revise the complete package. In the changelog, map each "
                "feedback item to a concrete change or explain why it was "
                "not adopted. Do not claim to have made changes that are not "
                "present in the revised package.",
            ]
        )
    return "\n".join(prompt) + "\n"


def load_or_create_run(
    out_dir: Path, challenge_id: str = "LIC-001"
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    run_path = out_dir / "run.json"
    if run_path.exists():
        with run_path.open(encoding="utf-8") as file:
            run = json.load(file)
        if run.get("benchmark_id") != challenge_id or "scenario" not in run:
            raise ValueError(
                f"{run_path} does not match challenge {challenge_id}"
            )
        return run

    seed = secrets.randbits(64)
    run = {
        "benchmark_id": challenge_id,
        "benchmark_version": "1.0",
        "created_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "scenario": make_scenario(seed, challenge_id),
    }
    run_path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    return run


def require_initial_submission(out_dir: Path) -> None:
    initial_dir = out_dir / "initial"
    missing = [
        path for path in OUTPUT_FILES if not (initial_dir / path).is_file()
    ]
    if missing:
        raise ValueError(
            "A revised phase requires a complete initial package; missing "
            f"{missing} from {initial_dir}"
        )


def write_prompt(args: argparse.Namespace) -> None:
    out_dir = Path(args.out)
    run = load_or_create_run(out_dir, args.challenge)
    feedback = None
    if args.phase == "revised" and not args.feedback_file:
        raise ValueError("--feedback-file is required for a revised prompt")
    if args.phase == "revised":
        require_initial_submission(out_dir)
    if args.phase == "initial" and args.feedback_file:
        raise ValueError("--feedback-file is only valid for a revised prompt")
    if args.feedback_file:
        feedback = Path(args.feedback_file).read_text(encoding="utf-8")
    prompt = build_prompt(
        load_instance(args.challenge), run["scenario"], args.phase, feedback
    )
    prompt_path = out_dir / f"prompt_{args.phase}.md"
    prompt_path.write_text(prompt, encoding="utf-8")
    print(f"Wrote {prompt_path} and {out_dir / 'run.json'}")


def parse_model_content(raw: bytes) -> str:
    response = json.loads(raw.decode("utf-8"))
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError(
            "Endpoint response is missing choices[0].message.content"
        ) from error
    if not isinstance(content, str):
        raise ValueError("Endpoint response content must be a string")
    return content


def unpack_submission(content: str, destination: Path) -> None:
    try:
        package = json.loads(content)
    except json.JSONDecodeError as error:
        raise ValueError(
            "Model response was not a JSON object; see raw_response.txt"
        ) from error
    if not isinstance(package, dict):
        raise ValueError("Model response must be a JSON object")
    missing = sorted(set(OUTPUT_FILES) - package.keys())
    extra = sorted(package.keys() - set(OUTPUT_FILES))
    if missing or extra:
        raise ValueError(
            f"Submission keys mismatch; missing={missing}, extra={extra}"
        )
    for relative_path in OUTPUT_FILES:
        content_value = package[relative_path]
        if not isinstance(content_value, str):
            raise ValueError(f"Submission value for {relative_path} must be a string")
    for relative_path in OUTPUT_FILES:
        output_path = destination / relative_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(package[relative_path], encoding="utf-8")


def run_model(args: argparse.Namespace) -> None:
    out_dir = Path(args.out)
    run = load_or_create_run(out_dir, args.challenge)
    feedback = None
    if args.phase == "revised":
        if not args.feedback_file:
            raise ValueError("--feedback-file is required for a revised run")
        require_initial_submission(out_dir)
        feedback = Path(args.feedback_file).read_text(encoding="utf-8")
    elif args.feedback_file:
        raise ValueError("--feedback-file is only valid for a revised run")

    prompt = build_prompt(
        load_instance(args.challenge), run["scenario"], args.phase, feedback
    )
    prompt_path = out_dir / f"prompt_{args.phase}.md"
    prompt_path.write_text(prompt, encoding="utf-8")
    request_body = json.dumps(
        {
            "model": args.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": args.temperature,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    api_key = os.environ.get(args.api_key_env)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        args.endpoint, data=request_body, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            raw_response = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Model endpoint returned HTTP {error.code}: {detail}"
        ) from error

    phase_dir = out_dir / args.phase
    phase_dir.mkdir(parents=True, exist_ok=True)
    raw_path = phase_dir / "raw_response.txt"
    raw_path.write_bytes(raw_response)
    content = parse_model_content(raw_response)
    (phase_dir / "model_response.txt").write_text(content, encoding="utf-8")
    unpack_submission(content, phase_dir)
    endpoint = urlsplit(args.endpoint)
    safe_netloc = endpoint.hostname or ""
    if endpoint.port is not None:
        safe_netloc = f"{safe_netloc}:{endpoint.port}"
    run["model"] = args.model
    run["endpoint"] = urlunsplit(
        (endpoint.scheme, safe_netloc, endpoint.path, "", "")
    )
    run["last_phase"] = args.phase
    (out_dir / "run.json").write_text(
        json.dumps(run, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Saved {args.phase} package to {phase_dir}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m lic_benchmark",
        description="Run and score the LIC-001 benchmark.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    list_command = commands.add_parser(
        "list", help="list available challenges"
    )
    list_command.set_defaults(func=list_challenges_command)

    prepare = commands.add_parser(
        "prepare", help="generate a dynamic scenario and a model prompt"
    )
    prepare.add_argument("--out", required=True, help="run output directory")
    prepare.add_argument("--challenge", default="LIC-001", help="challenge ID")
    prepare.add_argument(
        "--phase", choices=("initial", "revised"), default="initial"
    )
    prepare.add_argument("--feedback-file", help="panel feedback for revision")
    prepare.set_defaults(func=write_prompt)

    run = commands.add_parser(
        "run", help="call an OpenAI Chat Completions-compatible endpoint"
    )
    run.add_argument("--endpoint", required=True, help="full chat completions URL")
    run.add_argument("--model", required=True, help="endpoint model identifier")
    run.add_argument("--out", required=True, help="run output directory")
    run.add_argument("--challenge", default="LIC-001", help="challenge ID")
    run.add_argument(
        "--phase", choices=("initial", "revised"), default="initial"
    )
    run.add_argument("--feedback-file", help="panel feedback for revision")
    run.add_argument(
        "--api-key-env",
        default="OPENAI_API_KEY",
        help="environment variable containing the endpoint API key",
    )
    run.add_argument("--timeout", type=float, default=600)
    run.add_argument("--temperature", type=float, default=0.2)
    run.set_defaults(func=run_model)

    score = commands.add_parser("score", help="score reviewer evaluations")
    score.add_argument("evaluation", help="evaluation JSON file")
    score.add_argument("--out", required=True, help="output score report JSON")
    score.set_defaults(func=score_command)
    return parser


def score_command(args: argparse.Namespace) -> None:
    with Path(args.evaluation).open(encoding="utf-8") as file:
        evaluation = json.load(file)
    report = score_evaluation(evaluation)
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote score report to {output}")


def list_challenges_command(args: argparse.Namespace) -> None:
    del args
    challenges = [
        {
            "id": challenge_id,
            "title": challenge["title"],
            "domain": challenge["domain"],
            "geography": challenge.get("geography", "See challenge details"),
        }
        for challenge_id, challenge in sorted(load_challenges().items())
    ]
    print(json.dumps(challenges, indent=2))


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except (OSError, json.JSONDecodeError, ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
