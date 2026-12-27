# Orbit Scout

A small BSC wallet-safety agent traced with [Sentry Agent Tracing](https://docs.sentry.io/product/insights/ai-agents/).

Give it a BNB Chain address and it checks the BNB balance, transaction count, and whether the address is a smart contract, then returns a short risk verdict. It never asks for keys and only makes read-only JSON-RPC calls.

- **Model:** `openai-fast` via a free OpenAI-compatible endpoint (real token usage returned per call)
- **Harness:** ~150 lines of plain Python, no agent framework
- **Tools:** `get_bnb_balance`, `get_tx_count`, `is_contract` (public BSC RPC)
- **Tracing:** Sentry Python SDK, manual `gen_ai.invoke_agent` / `gen_ai.chat` / `gen_ai.execute_tool` spans with per-call token usage

## Run

```bash
pip install -r requirements.txt
SENTRY_DSN=<your-dsn> python agent.py --mode fixed --repeat 3
```

Without `SENTRY_DSN`, SDK envelopes are captured locally into the run JSON instead of being sent.

## The bug the traces found

Asking the agent to re-audit the same wallet 3 times in one conversation, buggy mode resent the full history every call and re-executed all 3 tools every round: **4,578 input tokens, 9 tool executions**. With a tool-result cache + trimmed history: **3,734 input tokens (−18%), 3 tool executions**, same verdict.

Demo replay of the real runs: https://goatleaf12.github.io/orbit-scout/

Submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02) on DEV.
