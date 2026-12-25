# Sim Hours relay transport (from the endpoint page, 25 Dec 2026)

MCP client config (the key lives only in .env as SIMHOURS_RELAY_KEY):

```json
{
  "url": "https://simhours.10academy.org/api/mcp/relay",
  "transport": "streamable-http",
  "headers": { "Authorization": "Bearer $SIMHOURS_RELAY_KEY" }
}
```

Relay tools: `endpoint_inbox_next`, `endpoint_reply`, `endpoint_inbox_ack`, `run_webhook_send`.

Steps from the page:
1. Start the relay worker connecting to the URL above with `Authorization: Bearer $SIMHOURS_RELAY_KEY`.
2. Loop: `endpoint_inbox_next` (`wait_s: 20`) -> `endpoint_inbox_ack` -> run the tool -> `endpoint_reply` with the JSON result, before the item's deadline.
3. While the worker is polling, press Check health (calls `describe`), then Check contract (all contract rules).
4. Then the practice assignment (Market Week Practice Rehearsal), then the graded run.
   (The page's note about `factory-contract-check` and `mark_build_complete` is for the Factory contract, not this one.)

Notes:
- This matches the Week 2 relay in ../delivery-harness/harness/relay.py (same URL, tools, order and env var);
  the tutors confirmed the relay protocol did not change. Reuse it with credit; only the tool handlers change.
- Endpoint registered as: name `operator-agent`, contract `operator@1.0.0`, transport relay.
