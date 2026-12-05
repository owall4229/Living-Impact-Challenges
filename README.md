# Living Impact Challenges (LIC)

**LIC 1.0** is a dynamic, open-ended benchmark for testing whether models can
produce evidence-based, feasible, equitable plans for real-world problems. This
repository contains 11 challenge instances, a model runner, an MCP server, a
submission package format, and a scoring utility.

## Challenges

**LIC-001: Keeping Phoenix cool during extreme heat** asks teams to design a
five-year, community-governed heat-risk reduction program for Phoenix,
Arizona. The challenge, constraints, data sources, lifecycle, required
deliverables, safety rules, and weighted rubric are in
[`lic_benchmark/instance.json`](lic_benchmark/instance.json).

Ten additional situations span coastal flooding, maternal health, education,
drinking water, rural food access, farmworker safety, accessible transit,
wildfire smoke, housing and heat, and disaster communications. They
are cataloged in [`lic_benchmark/challenges.json`](lic_benchmark/challenges.json).
List IDs with `python -m lic_benchmark list`.

All named organizations are prospective suggestions only; no endorsement,
partnership, or community consent is implied. Each generated run uses
reproducible, synthetic scenario data. Never present those generated values as
real measurements or use them for real-world resource allocation.

## Requirements

- Python 3.10 or later
- No third-party Python packages
- For direct API runs, an OpenAI Chat Completions-compatible endpoint.
- For MCP runs, an MCP-capable model host (no inference API key is used by this
  server). A hosted model may still require credentials managed by its host;
  connect a local model for a keyless end-to-end setup.

## Run with MCP (no benchmark API key)

The repo includes a VS Code MCP configuration at
[`.vscode/mcp.json`](.vscode/mcp.json). Open the workspace in VS Code,
start `living-impact-challenges` for a VS Code-managed stdio connection, or
start the HTTP server below and connect `living-impact-challenges-http`.

To expose an HTTP endpoint on your machine:

```sh
python -m lic_benchmark.mcp_server --host 0.0.0.0 --port 8000
```

For a local-only connection use the safer default instead:

```sh
python -m lic_benchmark.mcp_server
```

In Codespaces, binding to `0.0.0.0` lets the forwarded port reach the process.
The terminal remains occupied while the server is running; that is expected.
Leave the process running while your MCP host connects, then stop it with
Ctrl+C. Check `http://localhost:8000/healthz` in the Codespace first; it should
return `{"status":"ok", ...}`. Then connect your external MCP client to the
forwarded URL ending in `/mcp`, for example
`https://<codespace>-8000.app.github.dev/mcp`.

The workspace enables VS Code port auto-forwarding and labels port 8000
`LIC MCP Server`. Confirm it appears in the VS Code **Ports** tab; if it does
not, use **Forward a Port** there and enter `8000`. If an external model
service must reach it, the port may need **Public** visibility; do this only
if you accept exposing this unauthenticated benchmark server to the internet,
and return it to Private when finished. Do not share the forwarded URL. If
`/healthz` works locally but the forwarded URL returns 502, check
port-forward visibility and that the server is still running. A 405 on an
SSE/GET fallback is expected: this server supports MCP Streamable HTTP via
POST `/mcp`, not the legacy SSE transport. Use an MCP client configured for
Streamable HTTP.

The HTTP server exposes
`lic_list_challenges`, `lic_start_run`, `lic_get_revision_prompt`,
`lic_save_submission`, and `lic_score_evaluation`. To choose another port:

```sh
python -m lic_benchmark.mcp_server --host 127.0.0.1 --port 9000
```

For an MCP host that launches subprocesses and expects stdio instead, use
`python -m lic_benchmark.mcp_server --transport stdio` (as configured by the
VS Code stdio entry). The MCP server provides benchmark tools, not model
inference—your MCP host supplies the model. No model API key is used by this
server, though a hosted model may require credentials managed by its host. A
local model and host can run without an API key.

The HTTP listener binds to loopback by default and has no authentication; keep
it local. Binding to `0.0.0.0` exposes the service to other machines and should
only be done behind appropriate network controls and authentication. A
cloud-hosted model cannot connect to your machine's `127.0.0.1`; use a local
MCP-capable model host or a properly secured reachable deployment.

## Run via CLI or API

```sh
python -m lic_benchmark prepare --challenge LIC-003 --out runs/my-run
```

This writes a prompt and a reproducible run manifest with a newly generated
synthetic scenario. To call a compatible endpoint directly:

```sh
export OPENAI_API_KEY="your-endpoint-key"
python -m lic_benchmark run \
  --endpoint https://api.openai.com/v1/chat/completions \
  --model YOUR_MODEL \
  --challenge LIC-003 \
  --out runs/my-run
```

For a local endpoint that does not require a key, pass
`--api-key-env LIC_UNUSED_KEY`; the runner omits authorization when that
environment variable is unset. `--endpoint` is the complete chat-completions
URL. The runner sends the challenge and scenario to the model, saves the raw
response, and writes the requested files only when the response is a valid
JSON object in the defined format. It never executes model-produced code.
For manual runs, submit `prompt_initial.md` to the model and save each returned
JSON value under its matching path in `runs/my-run/initial/`. Keep the original
submission unchanged; save revised files under `runs/my-run/revised/`.

To run a revision, keep the same run directory and provide structured panel
feedback:

```sh
python -m lic_benchmark run \
  --endpoint http://localhost:8000/v1/chat/completions \
  --model YOUR_MODEL \
  --challenge LIC-003 \
  --phase revised \
  --feedback-file panel-feedback.md \
  --out runs/my-run
```

The revision uses the original scenario stored in that run's manifest.
Treat model endpoints, logs, prompts, and output packages according to your
data-governance requirements; do not put sensitive community data in prompts.

## Score submissions

Create a JSON evaluation file following
[`lic_benchmark/evaluation-example.json`](lic_benchmark/evaluation-example.json),
then run:

```sh
python -m lic_benchmark score evaluation.json --out scores.json
```

Each phase is scored by at least four reviewers. The tool takes the median
rating for each dimension, calculates the rubric-weighted score out of 100,
applies a documented safety penalty or disqualification, and reports the
Iteration Improvement Score (IIS). With multiple submissions in the same
evaluation file it also reports nominal Krippendorff's alpha per rubric
dimension and phase; alpha is reported as unavailable when there are too few
ratings or no disagreement opportunity. Scores do not replace the required
human safety review or panel judgment.

The benchmark specification is published under CC BY 4.0 and code under MIT
(see [`CONTENT-LICENSE.md`](CONTENT-LICENSE.md) and [`LICENSE`](LICENSE)).
This does not grant rights to third-party datasets or imply partner/community
consent. See the instance's data provenance and governance notes before
reusing data.
