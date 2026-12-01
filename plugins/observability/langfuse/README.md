# Langfuse Observability Plugin

This plugin ships bundled with Hermes but is **opt-in** — it only loads when
you explicitly enable it.

## Enable

```bash
# installs the exact-pinned SDK from the `observability` extra
pip install "hermes-agent[observability]"
hermes plugins enable observability/langfuse
```

Or check the box in the interactive `hermes plugins` UI.

Full walkthrough — self-hosted Langfuse on a Mac mini, Langfuse Cloud, env
reference, and day-2 operations — is in
[`docs/observability-setup.md`](../../../docs/observability-setup.md).

## Required credentials

Set these in `~/.hermes/.env`:

```bash
HERMES_LANGFUSE_PUBLIC_KEY=pk-lf-...
HERMES_LANGFUSE_SECRET_KEY=sk-lf-...
HERMES_LANGFUSE_BASE_URL=https://cloud.langfuse.com   # or your self-hosted URL
```

Without the SDK or credentials the hooks no-op silently — the plugin fails
open.

## Verify

```bash
hermes plugins list                 # observability/langfuse should show "enabled"
hermes chat -q "hello"              # then check Langfuse for a "Hermes turn" trace
```

A turn shows up as one `Hermes turn` trace containing a generation per API call
(`LLM call 0`, `LLM call 1`, …) plus one observation per tool call (`Tool:
read_file`). If the trace never appears, check that the keys start with `pk-lf-`
/ `sk-lf-` — the plugin refuses placeholder values on purpose, so a leftover
template key fails silently at flush time otherwise.

## Optional tuning

```bash
HERMES_LANGFUSE_ENV=production       # environment tag
HERMES_LANGFUSE_RELEASE=v1.0.0       # release tag
HERMES_LANGFUSE_SAMPLE_RATE=0.5      # sample 50% of traces
HERMES_LANGFUSE_MAX_CHARS=12000      # max chars per field (default: 12000)
HERMES_LANGFUSE_DEBUG=true           # verbose plugin logging
```

## Disable

```bash
hermes plugins disable observability/langfuse
```
