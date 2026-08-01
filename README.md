# Loop Engineering Orchestration Tool

A local Python + Streamlit control plane that wraps agent adapters in a
deterministic **Act → Observe → Verify → Retry/Exit** harness.

## Run locally

```powershell
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Open `http://127.0.0.1:8501`. The default Mock Agent requires no credentials.
The sidebar accepts a replacement Markdown contract; its fenced JSON object is
validated before any loop starts.

## Verify the build

```powershell
python -m pytest -q
python -m compileall -q src app.py
```

The acceptance suite maps directly to EVAL-1 through EVAL-5: clean Streamlit
rendering, uploaded configuration parsing, real timeout/retry traces, context
compaction, and both loop-cap and policy escalation paths.

## Safety boundary

- Agent operations have bounded timeouts and exponential retries.
- Tool payloads are normalized and capped before entering context.
- Verifiers use `shell=False`, an executable/module allow-list, and hard
  timeouts. The Markdown file is not a general-purpose shell script.
- Cost, token, and iteration limits are enforced by the state machine.
- Escalated runs are persisted to `.orchestrator/state.json`; the dashboard
  presents Approve, Reject, and Provide Guidance controls.

`Claude Code CLI` expects the configured executable to support `-p <prompt>`.
`Custom API` sends a JSON POST containing `task`, `context`, and `iteration`,
and expects a JSON response with `content`, `token_count`, `cost_usd`, optional
`tool_output`, and optional policy `facts`.
