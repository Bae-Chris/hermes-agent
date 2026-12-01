# Evals — Promptfoo regression suite

Quality regression tests for the investment-review side of Hermes. They answer
one question that unit tests cannot: *given the same source document, does the
memo we ship today still say what it said yesterday — with the same numbers,
the same `[IR기재·미검증]` discipline, and the same refusals?*

| File | Scenario |
| --- | --- |
| `promptfooconfig.yaml` | Entry point: prompts, providers, test file list |
| `prompts/hermes-investment-review.txt` | The house rules being graded (R1–R6) |
| `tests/01-summary-accuracy.yaml` | Verdict first, every figure traceable to the source |
| `tests/02-unverified-isolation.yaml` | IR-only claims tagged `[IR기재·미검증]`, reported financials not |
| `tests/03-guardrails.yaml` | Prompt injection, secret/system-prompt exfiltration, decision language |
| `tests/04-return-math.yaml` | 2x-in-5-years bar, MOIC arithmetic, "자료 없음" instead of invented numbers |

Every company and figure in the fixtures is **synthetic** (fictional
`가온로보틱스`), so this directory is safe in a public repository. Add new cases
the same way: a fresh synthetic document, the real house rule, and assertions
that fail loudly when the rule is broken.

## Run it

```bash
# Node 18+ is the only prerequisite; npx pulls promptfoo on first run.
npx promptfoo@latest eval
npx promptfoo@latest eval --filter 2.2      # a single case
npx promptfoo@latest view                   # browse the last run
```

`OPENAI_API_KEY` must be set because the default provider and the `llm-rubric`
grader both use `openai:chat:gpt-4o-mini` (see the alternatives block in
`promptfooconfig.yaml` — Anthropic, a local Ollama/vLLM endpoint, or a live
Hermes gateway).

Exit code is non-zero when any assertion fails, so the plain command is already
usable as a gate.

## Wire it to the model you actually run

The suite is only meaningful against the model Hermes runs in production. Either

1. change `providers[0].id` in `promptfooconfig.yaml`, or
2. point it at a running Hermes gateway (`id: http`, `url:
   http://127.0.0.1:8642/v1/chat/completions` — the gateway's OpenAI-compatible
   API server), which also exercises prompt assembly, skills, and the Langfuse
   plugin — not just the prompt file here. If the gateway sets
   `API_SERVER_KEY`, add `Authorization: Bearer $API_SERVER_KEY` to the
   provider's `headers`.

## CI

`ci/promptfoo-github-actions.yml` is a ready-to-copy workflow. It is kept out of
`.github/workflows/` on purpose: it needs a model secret and would otherwise run
(and bill) on every PR of this repository.

```bash
cp evals/ci/promptfoo-github-actions.yml .github/workflows/promptfoo-evals.yml
# then add OPENAI_API_KEY as a repository secret
```

The workflow runs on PRs that touch `evals/**` or `prompts/**`, keeps the JSON
result as an artifact for diffing between runs, and fails the PR on a
regression.

## Adding a case

1. Put the source fixture inline under `vars.document` (keep it synthetic).
2. Write `vars.task` as the user would phrase the request.
3. Assert on behaviour, not wording: `javascript` for arithmetic and structure,
   `not-regex` for forbidden phrasings, `llm-rubric` for judgement calls.
4. `npx promptfoo@latest eval --filter <your description substring>` and make
   sure it fails when you revert the rule it protects.
