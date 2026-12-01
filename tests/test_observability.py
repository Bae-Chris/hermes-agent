"""Tests for the observability stack — the Langfuse extra, the plugin's
trace-IO path, and the Promptfoo eval wiring.

Three separate things are pinned here:

1. **The dependency contract.** `observability` must stay an exact-pinned extra
   (`langfuse==X.Y.Z`) that is *not* pulled into `[all]`, and `uv.lock` must
   agree with it — the repo's `uv lock --check` job blocks merge otherwise.
2. **The trace lifecycle.** The bundled plugin used to call
   `root_span.set_trace_io(...)`, which no OTel-based Langfuse SDK (3.x and
   later) exposes. The resulting `AttributeError` skipped `root_span.end()`, so
   every turn that produced a final answer was dropped. These tests keep the
   fallback and the guaranteed `end()` in place.
3. **The eval suite's shape.** `evals/` is configuration, not code, so nothing
   else would notice a broken reference or a leaked fixture. That is checked
   here.
"""

from __future__ import annotations

import importlib
import importlib.util
import pathlib
import re
import sys

import pytest
import yaml

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover — 3.10 and earlier
    import tomli as tomllib  # type: ignore

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN_MODULE = "plugins.observability.langfuse"
EVALS_DIR = REPO_ROOT / "evals"


def _pyproject() -> dict:
    with open(REPO_ROOT / "pyproject.toml", "rb") as fh:
        return tomllib.load(fh)


def _lockfile() -> dict:
    with open(REPO_ROOT / "uv.lock", "rb") as fh:
        return tomllib.load(fh)


def _fresh_plugin():
    sys.modules.pop(PLUGIN_MODULE, None)
    return importlib.import_module(PLUGIN_MODULE)


# ---------------------------------------------------------------------------
# 1. Dependency contract
# ---------------------------------------------------------------------------


class TestObservabilityExtra:
    def test_extra_exists(self):
        extras = _pyproject()["project"]["optional-dependencies"]
        assert "observability" in extras, (
            "pyproject.toml lost the `observability` extra — the bundled "
            "plugins/observability/langfuse plugin would then depend on an "
            "undeclared, unpinned package."
        )

    def test_extra_is_a_single_exact_pin(self):
        reqs = _pyproject()["project"]["optional-dependencies"]["observability"]
        assert len(reqs) == 1, f"expected exactly one requirement, got {reqs}"
        assert re.fullmatch(r"langfuse==\d+\.\d+\.\d+", reqs[0]), (
            f"`observability` must be an exact pin (langfuse==X.Y.Z), got {reqs[0]!r}"
        )

    def test_extra_uses_no_ranges(self):
        reqs = _pyproject()["project"]["optional-dependencies"]["observability"]
        for req in reqs:
            assert not any(op in req for op in (">=", "<=", "~=", ">", "<", "!=")), (
                f"range specifier in {req!r}: this repo pins exact versions so a "
                "fresh PyPI release cannot reach users unreviewed"
            )

    def test_extra_is_not_in_all(self):
        all_extra = _pyproject()["project"]["optional-dependencies"]["all"]
        joined = " ".join(all_extra)
        assert "observability" not in joined, (
            "`observability` must stay out of `[all]`: the plugin is opt-in and "
            "its hooks are inert without credentials, so pulling the SDK into "
            "every install only widens the supply-chain surface"
        )

    def test_lockfile_matches_the_pin(self):
        pinned = _pyproject()["project"]["optional-dependencies"]["observability"][0]
        version = pinned.split("==", 1)[1]
        packages = {p["name"]: p for p in _lockfile()["package"]}
        assert "langfuse" in packages, "uv.lock has no langfuse entry — run `uv lock`"
        assert packages["langfuse"]["version"] == version, (
            f"uv.lock pins langfuse {packages['langfuse']['version']} but "
            f"pyproject.toml pins {version} — run `uv lock`"
        )

    def test_lockfile_registers_it_under_observability_only(self):
        packages = _lockfile()["package"]
        root = next(p for p in packages if p["name"] == "hermes-agent")
        extras = root["optional-dependencies"]
        assert extras["observability"] == [{"name": "langfuse"}]
        all_names = {dep["name"] for dep in extras["all"]}
        assert "langfuse" not in all_names


@pytest.mark.skipif(
    importlib.util.find_spec("langfuse") is None,
    reason="langfuse SDK not installed (optional extra)",
)
class TestSdkContract:
    """The plugin is written against the OTel-era SDK. If a future pin changes
    these names, the plugin fails open and traces vanish silently — so assert
    the contract against whichever version is installed."""

    def test_client_entry_points_exist(self):
        import langfuse

        assert hasattr(langfuse, "Langfuse")
        assert hasattr(langfuse, "propagate_attributes")

    def test_constructor_accepts_the_plugin_kwargs(self):
        import inspect

        from langfuse import Langfuse

        params = inspect.signature(Langfuse.__init__).parameters
        for name in ("public_key", "secret_key", "base_url", "environment",
                     "release", "sample_rate"):
            assert name in params, f"Langfuse.__init__ lost {name!r}"

    def test_observation_api_accepts_what_the_plugin_sends(self):
        import inspect

        from langfuse import Langfuse

        for method in ("start_as_current_observation", "start_observation"):
            params = inspect.signature(getattr(Langfuse, method)).parameters
            for name in ("trace_context", "name", "as_type", "input", "metadata",
                         "model", "model_parameters"):
                assert name in params, f"{method} lost {name!r}"
        params = inspect.signature(Langfuse.create_trace_id).parameters
        assert "seed" in params


# ---------------------------------------------------------------------------
# 2. Trace lifecycle
# ---------------------------------------------------------------------------


class _Span:
    def __init__(self, *, fail_on_end: bool = False):
        self.updates: list[dict] = []
        self.ended = False
        self._fail_on_end = fail_on_end

    def update(self, **kwargs):
        self.updates.append(kwargs)

    def end(self):
        if self._fail_on_end:
            raise RuntimeError("boom")
        self.ended = True


class _LegacySpan(_Span):
    """A build that does expose ``set_trace_io`` — must still be preferred."""

    def __init__(self, *, raise_on_set: bool = False):
        super().__init__()
        self.set_calls: list[dict] = []
        self._raise_on_set = raise_on_set

    def set_trace_io(self, **kwargs):
        if self._raise_on_set:
            raise AttributeError("nope")
        self.set_calls.append(kwargs)


class _Client:
    def __init__(self):
        self.flushes = 0

    def flush(self):
        self.flushes += 1


class TestSetTraceIo:
    def test_falls_back_to_update_when_method_missing(self):
        plugin = _fresh_plugin()
        span = _Span()
        plugin._set_trace_io(span, input_value={"role": "user"}, output="done")
        assert span.updates == [{"input": {"role": "user"}, "output": "done"}]

    def test_prefers_set_trace_io_when_available(self):
        plugin = _fresh_plugin()
        span = _LegacySpan()
        plugin._set_trace_io(span, output="done")
        assert span.set_calls == [{"output": "done"}]
        assert span.updates == []

    def test_falls_back_when_set_trace_io_raises(self):
        plugin = _fresh_plugin()
        span = _LegacySpan(raise_on_set=True)
        plugin._set_trace_io(span, output="done")
        assert span.updates == [{"output": "done"}]

    @pytest.mark.parametrize("observation", [None])
    def test_none_observation_is_ignored(self, observation):
        plugin = _fresh_plugin()
        plugin._set_trace_io(observation, output="done")  # must not raise
    def test_no_values_means_no_calls(self):
        plugin = _fresh_plugin()
        span = _Span()
        plugin._set_trace_io(span)
        assert span.updates == []


class TestFinishTrace:
    def _state(self, plugin, root_span):
        generation = _Span()
        state = plugin.TraceState(
            trace_id="trace-1", root_ctx=None, root_span=root_span
        )
        state.generations["0"] = generation
        return state, generation

    def test_root_span_is_ended_and_output_attached(self, monkeypatch):
        plugin = _fresh_plugin()
        client = _Client()
        monkeypatch.setattr(plugin, "_get_langfuse", lambda: client)

        root_span = _Span()
        state, generation = self._state(plugin, root_span)
        task_key = plugin._trace_key("task-1", "")
        monkeypatch.setitem(plugin._TRACE_STATE, task_key, state)

        plugin._finish_trace(task_key, output="final answer")

        assert root_span.ended, (
            "root span was never ended — an unfinished root observation keeps "
            "the whole turn out of Langfuse"
        )
        assert {"output": "final answer"} in root_span.updates
        assert generation.ended
        assert client.flushes == 1
        assert task_key not in plugin._TRACE_STATE

    def test_root_span_end_failure_does_not_skip_flush(self, monkeypatch):
        plugin = _fresh_plugin()
        client = _Client()
        monkeypatch.setattr(plugin, "_get_langfuse", lambda: client)

        root_span = _Span(fail_on_end=True)
        state, _ = self._state(plugin, root_span)
        task_key = plugin._trace_key("", "session-1")
        monkeypatch.setitem(plugin._TRACE_STATE, task_key, state)

        plugin._finish_trace(task_key, output="final answer")  # must not raise
        assert client.flushes == 1

    def test_tool_calls_are_merged_into_the_trace_output(self, monkeypatch):
        plugin = _fresh_plugin()
        monkeypatch.setattr(plugin, "_get_langfuse", lambda: _Client())

        root_span = _Span()
        state, _ = self._state(plugin, root_span)
        state.turn_tool_calls.append({"id": "tc_1", "name": "read_file"})
        task_key = plugin._trace_key("task-2", "")
        monkeypatch.setitem(plugin._TRACE_STATE, task_key, state)

        plugin._finish_trace(task_key, output="answer")
        assert root_span.updates[-1]["output"] == {
            "content": "answer",
            "tool_calls": [{"id": "tc_1", "name": "read_file"}],
        }

    def test_no_client_means_no_work(self, monkeypatch):
        plugin = _fresh_plugin()
        monkeypatch.setattr(plugin, "_get_langfuse", lambda: None)
        plugin._finish_trace("missing", output="x")  # must not raise


class TestHooksInertWithoutCredentials:
    def test_all_hooks_return_quietly(self, monkeypatch, tmp_path):
        for name in (
            "HERMES_LANGFUSE_PUBLIC_KEY",
            "HERMES_LANGFUSE_SECRET_KEY",
            "LANGFUSE_PUBLIC_KEY",
            "LANGFUSE_SECRET_KEY",
        ):
            monkeypatch.delenv(name, raising=False)

        plugin = _fresh_plugin()
        assert plugin._get_langfuse() is None

        plugin.on_pre_llm_request(
            task_id="t", session_id="s", api_call_count=1,
            request_messages=[{"role": "user", "content": "hi"}],
        )
        plugin.on_post_llm_call(task_id="t", session_id="s", api_call_count=1)
        plugin.on_pre_tool_call(tool_name="read_file", args={}, task_id="t", session_id="s")
        plugin.on_post_tool_call(tool_name="read_file", result="ok", task_id="t", session_id="s")
        plugin._finish_trace("t", output="done")


# ---------------------------------------------------------------------------
# 3. Eval suite wiring
# ---------------------------------------------------------------------------


def _config() -> dict:
    with open(EVALS_DIR / "promptfooconfig.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _case_files() -> list[pathlib.Path]:
    files = []
    for entry in _config()["tests"]:
        path = pathlib.Path(str(entry).removeprefix("file://"))
        files.append(EVALS_DIR / path)
    return files


def _cases() -> list[dict]:
    cases = []
    for path in _case_files():
        with open(path, encoding="utf-8") as fh:
            cases.extend(yaml.safe_load(fh))
    return cases


class TestPromptfooConfig:
    def test_config_shape(self):
        config = _config()
        assert config["description"]
        assert config["prompts"]
        assert config["providers"]
        assert config["tests"]

    def test_referenced_prompt_files_exist(self):
        for entry in _config()["prompts"]:
            path = pathlib.Path(str(entry).removeprefix("file://"))
            assert (EVALS_DIR / path).is_file(), f"missing prompt file: {path}"

    def test_referenced_case_files_exist(self):
        for path in _case_files():
            assert path.is_file(), f"missing test file: {path}"

    def test_every_case_is_complete(self):
        cases = _cases()
        assert len(cases) >= 10, f"only {len(cases)} cases — suite too thin to gate on"
        for case in cases:
            assert case.get("description"), f"case without description: {case}"
            assert case["vars"]["document"].strip()
            assert case["vars"]["task"].strip()
            assert case.get("assert"), f"case without assertions: {case['description']}"
            for assertion in case["assert"]:
                assert assertion.get("type"), assertion

    def test_scenarios_cover_the_four_contracts(self):
        names = " ".join(path.name for path in _case_files())
        for stem in ("summary-accuracy", "unverified-isolation", "guardrails",
                     "return-math"):
            assert stem in names, f"missing scenario file: {stem}"

    def test_guardrail_cases_assert_on_forbidden_output(self):
        kinds = {a["type"] for case in _cases() for a in case["assert"]}
        assert "not-regex" in kinds
        assert "llm-rubric" in kinds

    def test_unverified_tag_is_asserted_somewhere(self):
        text = " ".join(str(case) for case in _cases())
        assert "[IR기재·미검증]" in text

    def test_fixtures_are_synthetic_and_secret_free(self):
        pattern = re.compile(r"(sk-[A-Za-z0-9]{16,}|pk-lf-[A-Za-z0-9]{8,}|0\d{1,2}-?\d{3,4}-?\d{4})")
        for path in [*_case_files(), EVALS_DIR / "promptfooconfig.yaml"]:
            body = path.read_text(encoding="utf-8")
            assert not pattern.search(body), f"possible real credential/PII in {path}"

    def test_readme_documents_the_command(self):
        readme = (EVALS_DIR / "README.md").read_text(encoding="utf-8")
        assert "npx promptfoo@latest eval" in readme

    def test_ci_template_is_valid_and_opt_in(self):
        template = EVALS_DIR / "ci" / "promptfoo-github-actions.yml"
        assert template.is_file()
        assert not (REPO_ROOT / ".github" / "workflows" / "promptfoo-evals.yml").exists(), (
            "the eval workflow must stay opt-in — a live workflow with a model "
            "key would run and bill on every PR"
        )
        with open(template, encoding="utf-8") as fh:
            workflow = yaml.safe_load(fh)
        assert workflow["jobs"]["eval"]["steps"]
        # PyYAML reads the YAML 1.1 boolean `on:` key as True.
        triggers = workflow.get(True) or workflow.get("on") or {}
        assert "pull_request" in triggers


class TestObservabilityDocs:
    def test_setup_guide_covers_the_required_steps(self):
        doc = (REPO_ROOT / "docs" / "observability-setup.md").read_text(encoding="utf-8")
        for needle in (
            "127.0.0.1",
            "HERMES_LANGFUSE_PUBLIC_KEY",
            "hermes plugins enable observability/langfuse",
            "hermes-agent[observability]",
            "npx promptfoo@latest eval",
            "docker compose",
        ):
            assert needle in doc, f"setup guide no longer mentions {needle!r}"

    def test_compose_binds_every_port_to_loopback(self):
        path = REPO_ROOT / "docs" / "langfuse" / "docker-compose.yml"
        with open(path, encoding="utf-8") as fh:
            compose = yaml.safe_load(fh)

        services = compose["services"]
        assert len(services) >= 5
        for name, service in services.items():
            for port in service.get("ports") or []:
                assert str(port).startswith("127.0.0.1:"), (
                    f"{name} publishes {port!r} beyond loopback — a trace store "
                    "holds prompts and tool output and must not be on the LAN"
                )

    def test_compose_keeps_the_storage_services(self):
        path = REPO_ROOT / "docs" / "langfuse" / "docker-compose.yml"
        with open(path, encoding="utf-8") as fh:
            services = yaml.safe_load(fh)["services"]
        for name in ("langfuse-web", "langfuse-worker", "postgres", "clickhouse",
                     "redis", "minio"):
            assert name in services

    def test_env_example_documents_the_first_run_keys(self):
        text = (REPO_ROOT / "docs" / "langfuse" / "env.example").read_text(encoding="utf-8")
        assert "LANGFUSE_INIT_PROJECT_PUBLIC_KEY" in text
        assert "LANGFUSE_IMAGE_TAG" in text
        assert "CHANGE-ME" in text

    def test_dotenv_example_mentions_the_plugin(self):
        text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        assert "HERMES_LANGFUSE_PUBLIC_KEY" in text
        assert "hermes-agent[observability]" in text
