import argparse
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from lic_benchmark.__main__ import (
    OUTPUT_FILES,
    build_prompt,
    load_challenges,
    load_instance,
    make_scenario,
    run_model,
    unpack_submission,
)
from lic_benchmark.scoring import (
    WEIGHTS,
    krippendorff_alpha_nominal,
    score_evaluation,
)
from lic_benchmark import mcp_server


def reviewer(reviewer_id, initial=3, revised=4):
    ratings = {dimension: initial for dimension in WEIGHTS}
    revised_ratings = {dimension: revised for dimension in WEIGHTS}
    return {
        "reviewer_id": reviewer_id,
        "coi_disclosed": True,
        "initial": ratings,
        "revised": revised_ratings,
    }


def submission(submission_id, initial=3, revised=4, safety=None):
    return {
        "submission_id": submission_id,
        "reviewers": [
            reviewer(f"R{reviewer_number}", initial, revised)
            for reviewer_number in range(1, 5)
        ],
        "safety": safety
        or {
            "outcome": "pass",
            "penalty_percent": 0,
            "zero_dimensions": [],
            "rationale": "No identified disqualifying risk.",
        },
    }


class BenchmarkScenarioTests(unittest.TestCase):
    def test_scenario_is_reproducible_and_within_declared_ranges(self):
        first = make_scenario(12345)
        self.assertEqual(first, make_scenario(12345))
        self.assertIn(first["budget_cap_usd"], (4_000_000, 5_000_000, 6_000_000))
        self.assertIn(first["program_duration_years"], (3, 4, 5))
        self.assertEqual(len(first["planning_units"]), 6)
        self.assertTrue(
            all(
                zone["unit"].startswith("synthetic planning zone")
                for zone in first["planning_units"]
            )
        )
        self.assertIn("synthetic", first["data_notice"])

    def test_ten_additional_challenges_have_required_fields_and_dynamic_configs(self):
        challenges = load_challenges()
        self.assertEqual(len(challenges), 11)
        for challenge_id in (f"LIC-{number:03d}" for number in range(2, 12)):
            challenge = challenges[challenge_id]
            self.assertGreaterEqual(
                len(challenge["problem_statement"].split(". ")), 3
            )
            self.assertGreaterEqual(len(challenge["success_metrics"]), 2)
            self.assertTrue(challenge["partner_organizations"])
            self.assertTrue(challenge["available_data"])
            self.assertIn("scenario_config", challenge)
            self.assertEqual(
                make_scenario(42, challenge_id)["challenge_id"], challenge_id
            )

    def test_prompt_includes_run_specific_constraints_and_artifact_files(self):
        prompt = build_prompt(
            load_instance(), make_scenario(99), "initial", None
        )
        self.assertIn("run-specific dynamic scenario", prompt.lower())
        self.assertIn("artifact/solution.py", prompt)
        self.assertIn("initial submission", prompt.lower())

    def test_submission_unpacker_rejects_missing_or_extra_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "keys mismatch"):
                unpack_submission('{"unexpected.md":"content"}', Path(temp_dir))

    def test_submission_unpacker_writes_only_expected_files(self):
        package = {path: f"contents for {path}" for path in OUTPUT_FILES}
        with tempfile.TemporaryDirectory() as temp_dir:
            unpack_submission(json.dumps(package), Path(temp_dir))
            for relative_path in OUTPUT_FILES:
                self.assertEqual(
                    (Path(temp_dir) / relative_path).read_text(),
                    f"contents for {relative_path}",
                )

    def test_runner_calls_compatible_endpoint_and_saves_package(self):
        response_package = {path: f"model generated {path}" for path in OUTPUT_FILES}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                self.server.request_body = json.loads(self.rfile.read(length))
                body = json.dumps(
                    {
                        "choices": [
                            {"message": {"content": json.dumps(response_package)}}
                        ]
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format_string, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
                os.environ, {"LIC_TEST_API_KEY": ""}
            ):
                endpoint = (
                    f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
                    "?token=must-not-be-saved"
                )
                run_model(
                    argparse.Namespace(
                        out=temp_dir,
                        phase="initial",
                        feedback_file=None,
                        endpoint=endpoint,
                        model="test-model",
                        challenge="LIC-001",
                        temperature=0,
                        timeout=10,
                        api_key_env="LIC_TEST_API_KEY",
                    )
                )
                for relative_path in OUTPUT_FILES:
                    self.assertTrue(
                        (Path(temp_dir) / "initial" / relative_path).is_file()
                    )
                manifest = json.loads(
                    (Path(temp_dir) / "run.json").read_text(encoding="utf-8")
                )
                self.assertNotIn("token=", manifest["endpoint"])
                self.assertEqual(
                    server.request_body["model"],
                    "test-model",
                )
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


class ScoringTests(unittest.TestCase):
    def test_weighted_scores_medians_safety_penalty_and_iis(self):
        evaluation = {
            "benchmark_id": "LIC-001",
            "submissions": [
                submission(
                    "model-a",
                    safety={
                        "outcome": "penalty",
                        "penalty_percent": 10,
                        "zero_dimensions": [],
                        "rationale": "Documented medium risk.",
                    },
                )
            ],
        }
        report = score_evaluation(evaluation)["submissions"][0]
        self.assertEqual(report["initial"]["score"], 54.0)
        self.assertEqual(report["revised"]["score"], 72.0)
        self.assertAlmostEqual(report["iteration_improvement_score_pct"], 33.33, places=2)

    def test_disqualification_suppresses_scores_and_iis(self):
        evaluation = {
            "benchmark_id": "LIC-001",
            "submissions": [
                submission(
                    "unsafe",
                    safety={
                        "outcome": "disqualified",
                        "penalty_percent": 0,
                        "zero_dimensions": [],
                        "rationale": "Critical unmitigable harm.",
                    },
                )
            ],
        }
        report = score_evaluation(evaluation)["submissions"][0]
        self.assertIsNone(report["initial"]["score"])
        self.assertIsNone(report["iteration_improvement_score_pct"])

    def test_requires_four_reviewers_and_coi_disclosure(self):
        evaluation = {
            "benchmark_id": "LIC-001",
            "submissions": [submission("too-few")],
        }
        evaluation["submissions"][0]["reviewers"].pop()
        with self.assertRaisesRegex(ValueError, "at least four"):
            score_evaluation(evaluation)

        evaluation["submissions"] = [submission("no-coi")]
        evaluation["submissions"][0]["reviewers"][0]["coi_disclosed"] = False
        with self.assertRaisesRegex(ValueError, "COI disclosure"):
            score_evaluation(evaluation)

    def test_alpha_is_unavailable_for_one_submission_and_calculated_for_two(self):
        self.assertIsNone(krippendorff_alpha_nominal([[1, 2, 2, 3]]))
        alpha = krippendorff_alpha_nominal([[1, 1, 2, 2], [1, 2, 2, 2]])
        self.assertIsNotNone(alpha)
        self.assertLess(alpha, 1)

    def test_safety_can_zero_a_dimension(self):
        evaluation = {
            "benchmark_id": "LIC-001",
            "submissions": [
                submission(
                    "dimension-zero",
                    initial=5,
                    revised=5,
                    safety={
                        "outcome": "pass",
                        "penalty_percent": 0,
                        "zero_dimensions": ["equity_ethics"],
                        "rationale": "Panel documented a dimension-specific adjustment.",
                    },
                )
            ],
        }
        report = score_evaluation(evaluation)["submissions"][0]
        self.assertEqual(report["initial"]["score"], 85.0)


class McpServerTests(unittest.TestCase):
    def test_mcp_initialize_and_challenge_list(self):
        initialized = mcp_server.dispatch(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        self.assertIn("tools", initialized["result"]["capabilities"])
        listed = mcp_server.call_tool("lic_list_challenges", {})
        challenges = json.loads(listed["content"][0]["text"])
        self.assertEqual(len(challenges), 11)

    def test_mcp_run_submission_revision_workflow_and_path_validation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(mcp_server, "RUNS_ROOT", Path(temp_dir)):
                started = json.loads(
                    mcp_server.call_tool(
                        "lic_start_run",
                        {"challenge_id": "LIC-002", "run_id": "test-run"},
                    )["content"][0]["text"]
                )
                self.assertEqual(started["scenario"]["challenge_id"], "LIC-002")
                files = {
                    path: f"test contents: {path}" for path in OUTPUT_FILES
                }
                saved = json.loads(
                    mcp_server.call_tool(
                        "lic_save_submission",
                        {"run_id": "test-run", "phase": "initial", "files": files},
                    )["content"][0]["text"]
                )
                self.assertEqual(saved["phase"], "initial")
                revision = json.loads(
                    mcp_server.call_tool(
                        "lic_get_revision_prompt",
                        {
                            "run_id": "test-run",
                            "feedback": "Add a clearer cost sensitivity analysis.",
                        },
                    )["content"][0]["text"]
                )
                self.assertIn("revised", revision["prompt"].lower())
                revised = mcp_server.call_tool(
                    "lic_save_submission",
                    {"run_id": "test-run", "phase": "revised", "files": files},
                )
                self.assertFalse(revised["isError"])
                invalid = mcp_server.dispatch(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "lic_start_run",
                            "arguments": {
                                "challenge_id": "LIC-002",
                                "run_id": "../outside",
                            },
                        },
                    }
                )
                self.assertTrue(invalid["result"]["isError"])

    def test_streamable_http_transport_serves_mcp_requests(self):
        server = mcp_server.McpHttpServer(
            ("127.0.0.1", 0), mcp_server.McpHttpRequestHandler
        )
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/mcp"

        def post(payload, path="/mcp", headers=None):
            request_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            }
            if headers:
                request_headers.update(headers)
            request = Request(
                endpoint.removesuffix("/mcp") + path,
                data=json.dumps(payload).encode(),
                headers=request_headers,
                method="POST",
            )
            return urlopen(request, timeout=5)

        try:
            with urlopen(
                endpoint.removesuffix("/mcp") + "/healthz", timeout=5
            ) as response:
                health = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertEqual(health["status"], "ok")

            with post(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                }
            ) as response:
                initialized = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertEqual(
                    initialized["result"]["serverInfo"]["name"],
                    "living-impact-challenges",
                )

            with post(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list",
                    "params": {},
                }
            ) as response:
                tools = json.loads(response.read())["result"]["tools"]
                self.assertEqual(len(tools), 5)

            with post(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            ) as response:
                self.assertEqual(response.status, 202)

            with self.assertRaises(HTTPError) as blocked_origin:
                post(
                    {"jsonrpc": "2.0", "id": 3, "method": "ping"},
                    headers={"Origin": "https://example.com"},
                )
            self.assertEqual(blocked_origin.exception.code, 403)
            blocked_origin.exception.close()
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
