# Loop Harness Configuration

This Markdown document is the source of truth for the deterministic agent
harness. The fenced JSON block is machine-readable; the surrounding prose can
be used to document why a limit or policy exists.

```json
{
  "agent": {
    "provider": "mock",
    "command": "claude",
    "custom_api_url": "http://127.0.0.1:9000/act",
    "final_answer_after": 2
  },
  "harness": {
    "timeout_seconds": 15.0,
    "max_retries": 3,
    "retry_backoff_seconds": 0.25,
    "blocked_command_patterns": [
      "rm -rf",
      "Remove-Item -Recurse",
      "shutdown",
      "format "
    ]
  },
  "limits": {
    "max_loops": 5,
    "max_cost_usd": 0.25,
    "max_tokens": 8000
  },
  "context": {
    "compaction_every": 3,
    "tool_output_max_tokens": 500
  },
  "verifiers": [
    {
      "name": "Python test suite",
      "command": ["python", "-m", "pytest", "-q"],
      "timeout_seconds": 60.0
    },
    {
      "name": "Source compilation",
      "command": ["python", "-m", "compileall", "-q", "src", "app.py"],
      "timeout_seconds": 30.0
    }
  ],
  "human_escalation_triggers": [
    {
      "field": "refund_amount",
      "operator": ">",
      "value": 100,
      "message": "Refunds above $100 require developer approval."
    }
  ]
}
```

## Guardrail notes

- Verifier commands run without a shell and must use an allow-listed Python
  executable or quality tool.
- Destructive command patterns are rejected before an agent command starts.
- Cost, token, and loop limits are hard circuit breakers.
