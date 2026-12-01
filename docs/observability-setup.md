# Observability setup — Langfuse traces + Promptfoo evals

Two independent pieces, one purpose: know what the agent did, and know whether
it still does it well.

| Pillar | Question it answers | Where it lives |
| --- | --- | --- |
| **Langfuse** (runtime tracing) | What exactly did this turn do — which prompt went out, which model answered, which tools ran, what did they cost? | bundled plugin `plugins/observability/langfuse` |
| **Promptfoo** (quality regression) | Did today's model + prompt still produce the memo we agreed on? | `evals/` |

Both are opt-in and both are no-ops when unconfigured: without the SDK or
credentials the Langfuse hooks return immediately, and Promptfoo only runs when
you invoke it.

```
                       ┌─────────────────────────┐
  hermes chat  ───────►│  agent loop             │
  gateway      ───────►│   ├─ LLM call           │──► provider (OpenAI, Anthropic, …)
  cron         ───────►│   └─ tool call          │
                       └──────────┬──────────────┘
                                  │ plugin hooks (pre/post per call)
                                  ▼
                       ┌─────────────────────────┐
                       │ observability/langfuse  │  inert unless enabled + keyed
                       └──────────┬──────────────┘
                                  ▼  OTLP/HTTP
                       ┌─────────────────────────┐
                       │ Langfuse (127.0.0.1:3000)│  cloud or your Mac mini
                       └─────────────────────────┘

  evals/promptfooconfig.yaml ──► npx promptfoo eval ──► pass / fail gate
```

---

# Part A — Langfuse

## A1. Pick a deployment

| | Langfuse Cloud | Self-hosted on the Mac mini |
| --- | --- | --- |
| Setup time | minutes (sign up, copy two keys) | ~10 min the first time, plus a ~1 GB image pull |
| Cost | free tier, then usage-based | free; you pay in disk and RAM |
| Data leaves the machine | yes (prompts, tool I/O, model output) | no |
| Backups / HA | theirs | yours (compose stack has neither) |
| Good for | trying it, small teams, non-sensitive traffic | client IR material, contract text, anything under NDA |

The compose stack is what Langfuse documents for "local use and a single test
VM": it has no high availability, scaling, or backup. That is the right
trade-off for a personal assistant on your own hardware — just do not point a
team at it.

## A2. Self-hosted on the Mac mini

**Prerequisite.** Docker Desktop for Mac (Apple silicon or Intel). Upstream
sizes the compose stack at *at least* 4 vCPU, 16 GiB RAM and 100 GiB disk for
seven services — a 16 GB Mac mini is exactly at that floor, so give Langfuse the
machine rather than running a local model next to it.

This repository ships the stack with one change from upstream: **every published
port is bound to `127.0.0.1`**, so the UI and the datastores are reachable only
from the Mac mini itself. A trace store holds prompts, tool arguments and model
output; keep it off the LAN unless you have put a reverse proxy with
authentication in front.

```bash
cd <this repo>

# 1. secrets + first-run keys
cp docs/langfuse/env.example docs/langfuse/.env
#    fill every CHANGE-ME:  openssl rand -hex 32
#    (DATABASE_URL needs POSTGRES_PASSWORD; the three S3 secret keys must
#     equal MINIO_ROOT_PASSWORD — see the comments in the file)

# 2. start the stack (7 containers)
docker compose -f docs/langfuse/docker-compose.yml \
               --env-file docs/langfuse/.env up -d

# 3. wait for the web container (typically 2–3 minutes on first pull)
for i in $(seq 1 60); do
  curl -sf http://127.0.0.1:3000/api/public/health && break
  sleep 5
done
docker compose -f docs/langfuse/docker-compose.yml ps
```

`/api/public/health` returns `{"status":"OK","version":"…"}` when the UI is up.

**Get the project keys.** Two ways:

- *Headless (recommended).* Set `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` and
  `LANGFUSE_INIT_PROJECT_SECRET_KEY` in `docs/langfuse/env.example` **before**
  the first boot. Langfuse creates the org, the project and that exact key pair
  on startup, so nothing has to be clicked and the keys never change. They must
  start with `pk-lf-` / `sk-lf-` — the Hermes plugin rejects placeholder values
  by design (`#23823`: the SDK accepts bad keys silently and drops traces later).
- *UI.* Open <http://127.0.0.1:3000>, create the account Langfuse asks for
  (there is no default login), then *Settings → API Keys → Create*.

**Image pin.** `LANGFUSE_IMAGE_TAG` defaults to the `4` minor line. Pin an exact
patch release you have run, for the same reason `pyproject.toml` pins PyPI
packages: an unattended `docker compose pull` should not be able to change what
your trace pipeline is.

## A3. Point Hermes at it

```bash
# 1. the SDK (exact-pinned in pyproject.toml as the `observability` extra)
pip install "hermes-agent[observability]"
#    or, in a checkout:  uv sync --extra observability

# 2. credentials — ~/.hermes/.env
cat >> ~/.hermes/.env <<'ENV'
HERMES_LANGFUSE_PUBLIC_KEY=pk-lf-...
HERMES_LANGFUSE_SECRET_KEY=sk-lf-...
HERMES_LANGFUSE_BASE_URL=http://127.0.0.1:3000
ENV

# 3. turn the plugin on (it is bundled but opt-in)
hermes plugins enable observability/langfuse
hermes plugins list          # observability/langfuse → enabled

# 4. prove it
hermes chat -q "hello"
```

Then open <http://127.0.0.1:3000> → *Tracing*. You should see one trace named
**Hermes turn** per turn, containing a generation per API call (`LLM call 0`,
`LLM call 1`, …) and a tool observation per tool call (`Tool: read_file`).

Using Langfuse Cloud instead? Skip A2, set
`HERMES_LANGFUSE_BASE_URL=https://cloud.langfuse.com` (or drop the variable —
it is the default), and use the keys from your cloud project.

## A4. What is traced, and what is not

The plugin records, per span: message roles and truncated content, tool name and
arguments, tool result (with `read_file` payloads reduced to a head/tail preview
rather than the whole file), model, provider, token usage and an estimated cost
from `agent/usage_pricing.py`.

Tuning knobs, all optional, all in `~/.hermes/.env`:

| Variable | Default | Use it when |
| --- | --- | --- |
| `HERMES_LANGFUSE_SAMPLE_RATE` | `1.0` | you want 10% of turns (`0.1`) to keep disk flat |
| `HERMES_LANGFUSE_MAX_CHARS` | `12000` | a field limit — lower it for long tool outputs |
| `HERMES_LANGFUSE_ENV` | unset | tag traces `production` / `local` |
| `HERMES_LANGFUSE_RELEASE` | unset | tag traces with a version so a regression is attributable |
| `HERMES_LANGFUSE_DEBUG` | `false` | the hooks say nothing when they fail; this makes them log |

What is **not** covered: audio, images and other binary tool results beyond a
size marker, and anything the agent never sends to a provider. Credentials are
never traced — the plugin only reads them to construct the client.

## A5. Day-2 operations

```bash
# logs
docker compose -f docs/langfuse/docker-compose.yml logs -f langfuse-web

# stop (keeps data)
docker compose -f docs/langfuse/docker-compose.yml down

# stop and throw the traces away — irreversible
docker compose -f docs/langfuse/docker-compose.yml down -v

# upgrade: bump LANGFUSE_IMAGE_TAG in docs/langfuse/.env, then
docker compose -f docs/langfuse/docker-compose.yml --env-file docs/langfuse/.env pull
docker compose -f docs/langfuse/docker-compose.yml --env-file docs/langfuse/.env up -d
```

- **Disk.** ClickHouse is what grows (spans + events), MinIO grows with media.
  Check with `docker system df -v`; a personal assistant at a few hundred turns
  a day stays in the low single-digit GB. If it gets away from you, lower the
  sample rate before you delete anything.
- **Backup.** The compose stack has none. Either `docker compose stop`, copy the
  named volumes (`langfuse_postgres_data`, `langfuse_clickhouse_data`,
  `langfuse_minio_data`), or use Langfuse's batch export to S3.
- **Turning it off** is `hermes plugins disable observability/langfuse`; the
  agent behaves identically with the plugin off, on, or misconfigured.

---

# Part B — Promptfoo

`evals/` holds a regression suite for the investment-review behaviour: verdict
first, every figure traceable to the source document, `[IR기재·미검증]` applied to
IR-only claims and *not* to reported financials, no decision language, no
secret or system-prompt disclosure, and the 2x-in-5-years return arithmetic.
See `evals/README.md` for the case list and how to add one.

```bash
# Node 18+; npx fetches promptfoo on first run
export OPENAI_API_KEY=...        # default model + llm-rubric grader

npx promptfoo@latest eval                        # whole suite
npx promptfoo@latest eval --filter 3.1           # prompt-injection case only
npx promptfoo@latest view                        # browse the last result
```

Exit code is non-zero when an assertion fails, so this is already a gate. The
suite is only meaningful against the model you actually run — either change
`providers[0].id` in `evals/promptfooconfig.yaml`, or point it at a running
Hermes gateway (`id: http`, `http://127.0.0.1:8642/v1/chat/completions` — the
gateway's OpenAI-compatible API server, `gateway/platforms/api_server.py`), which
exercises prompt assembly and the plugin stack too.

**CI.** `evals/ci/promptfoo-github-actions.yml` is a ready workflow, kept out of
`.github/workflows/` so it does not run (and bill) on every PR until you opt in:

```bash
cp evals/ci/promptfoo-github-actions.yml .github/workflows/promptfoo-evals.yml
gh secret set OPENAI_API_KEY
```

**Cadence that works in practice:** the suite on every PR that touches prompts,
skills or `evals/`; a nightly run against the production model to catch provider
drift; and one run right after any model upgrade, before it reaches real work.

---

# Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `hermes plugins list` shows the plugin but no traces appear | SDK missing, or plugin not enabled | `pip install "hermes-agent[observability]"`, then `hermes plugins enable observability/langfuse` |
| One warning: "credentials look like placeholders" | key is `placeholder` / `test-key` / not prefixed `pk-lf-` / `sk-lf-` | paste the real key from Langfuse *Settings → API Keys* |
| Traces stop after a real key was added mid-session | the plugin caches its init failure for the process | restart the process |
| UI unreachable from another machine on the LAN | intended — ports are bound to `127.0.0.1` | use SSH port-forwarding (`ssh -L 3000:127.0.0.1:3000 macmini`), not a firewall hole |
| `docker compose up` healthy but `/api/public/health` 502s | web still migrating on a big first boot | wait, then `logs langfuse-web` |
| Promptfoo fails only on `llm-rubric` cases | grading model differs from the one under test | set `defaultTest.options.provider` and `providers[0]` to the same model |
| Promptfoo says a case "passes" for the wrong reason | assertions too loose (a `contains` that matched a refusal) | tighten to `javascript`/`not-regex`; check the case fails when you revert the rule it protects |
