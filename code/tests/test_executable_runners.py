"""
Tests for executable_runners/service.py.
Docker SDK is mocked; pure helper functions tested directly.
"""
import io
import json
import os
import tarfile
import pytest
from unittest.mock import MagicMock, patch


# ── Pure helper: _remap_image_uri ─────────────────────────────────────────────

def test_remap_image_uri_no_env(monkeypatch):
    monkeypatch.delenv("EXECUTABLE_REGISTRY_HOST", raising=False)
    # Re-import after env change to pick up module-level constant
    import importlib
    import executable_runners.docker_utils as docker_mod
    importlib.reload(docker_mod)

    result = docker_mod._remap_image_uri("executable_registry:5000/edes-cgm:1.0.0")
    assert result == "executable_registry:5000/edes-cgm:1.0.0"


def test_remap_image_uri_with_env(monkeypatch):
    monkeypatch.setenv("EXECUTABLE_REGISTRY_HOST", "localhost:5000")
    import importlib
    import executable_runners.docker_utils as docker_mod
    importlib.reload(docker_mod)

    result = docker_mod._remap_image_uri("executable_registry:5000/edes-cgm:1.0.0")
    assert result == "localhost:5000/edes-cgm:1.0.0"


def test_remap_image_uri_no_slash(monkeypatch):
    monkeypatch.setenv("EXECUTABLE_REGISTRY_HOST", "localhost:5000")
    import importlib
    import executable_runners.docker_utils as docker_mod
    importlib.reload(docker_mod)

    # No slash in URI → returned unchanged
    result = docker_mod._remap_image_uri("edes-cgm:1.0.0")
    assert result == "edes-cgm:1.0.0"


# ── Pure helper: _make_dir_tar ────────────────────────────────────────────────

def test_make_dir_tar_returns_bytes_with_directory():
    from executable_runners.docker_utils import _make_dir_tar

    result = _make_dir_tar("data")

    assert isinstance(result, io.BytesIO)
    result.seek(0)
    with tarfile.open(fileobj=result) as tar:
        members = tar.getmembers()
    assert len(members) == 1
    assert members[0].name == "data"
    assert members[0].isdir()


# ── _parse_image_ref (executable_manager) ─────────────────────────────────────────

def test_parse_image_ref_with_prefix_and_tag():
    from executable_manager.logic import parse_image_ref as _parse_image_ref
    name, tag = _parse_image_ref("executable_registry:5000/lung-function-model:1.0.0")
    assert name == "lung-function-model"
    assert tag == "1.0.0"


def test_parse_image_ref_no_tag():
    from executable_manager.logic import parse_image_ref as _parse_image_ref
    name, tag = _parse_image_ref("myimage")
    assert name == "myimage"
    assert tag == "latest"


def test_parse_image_ref_no_registry_prefix():
    from executable_manager.logic import parse_image_ref as _parse_image_ref
    name, tag = _parse_image_ref("edes-cgm:1.0.0")
    assert name == "edes-cgm"
    assert tag == "1.0.0"


# ── ExecutableRunnersService.handle_model_runner_request ───────────────────────────

@pytest.fixture
def runner_svc(mocker):
    from executable_runners.service import ExecutableRunnersService
    svc = ExecutableRunnersService(host="localhost")
    mocker.patch.object(svc, "_publish")
    return svc


def _published_queues(svc):
    return [c[0][0] for c in svc._publish.call_args_list]


def _published_payloads(svc, queue):
    return [c[0][1] for c in svc._publish.call_args_list if c[0][0] == queue]


def test_handle_model_runner_request_success(mocker, runner_svc):
    mocker.patch.object(
        runner_svc,
        "_fetch_executable_info",
        return_value={
            "image_uri": "localhost:5000/edes-cgm:1.0.0",
            "execution_command": ["julia", "run.jl"],
            "env_vars": {},
        },
    )
    # _run_container returns (outputs, stage_timings) (per-stage timing breakdown).
    mocker.patch("executable_runners.service._run_container",
                 return_value=({"result": 42.0}, {"image_check_ms": 0, "exec_ms": 5}))

    msg = {"message": "run", "payload": {
        "run_id": "run-001",
        "executable_id": "edes-cgm",
        "inputs": {"glucose": 5.5},
    }}
    runner_svc.handle_model_runner_request(msg)

    queues = _published_queues(runner_svc)
    assert "executable.runner.results" in queues
    assert "executable.runner.status" in queues

    results_payloads = _published_payloads(runner_svc, "executable.runner.results")
    assert results_payloads[0]["payload"]["status"] == "ok"
    assert results_payloads[0]["payload"]["outputs"] == {"result": 42.0}


def test_handle_model_runner_request_model_not_found(mocker, runner_svc):
    mocker.patch.object(runner_svc, "_fetch_executable_info", return_value={})

    msg = {"message": "run", "payload": {
        "run_id": "run-002",
        "executable_id": "nonexistent",
        "inputs": {},
    }}
    runner_svc.handle_model_runner_request(msg)

    results_payloads = _published_payloads(runner_svc, "executable.runner.results")
    assert results_payloads[0]["payload"]["status"] == "error"
    assert "not found" in results_payloads[0]["payload"]["error"]


def test_handle_model_runner_request_container_error(mocker, runner_svc):
    mocker.patch.object(
        runner_svc,
        "_fetch_executable_info",
        return_value={
            "image_uri": "localhost:5000/edes-cgm:1.0.0",
            "execution_command": [],
            "env_vars": {},
        },
    )
    mocker.patch(
        "executable_runners.service._run_container",
        side_effect=RuntimeError("Container exited 1"),
    )

    msg = {"message": "run", "payload": {
        "run_id": "run-003",
        "executable_id": "edes-cgm",
        "inputs": {},
    }}
    runner_svc.handle_model_runner_request(msg)

    results_payloads = _published_payloads(runner_svc, "executable.runner.results")
    assert results_payloads[0]["payload"]["status"] == "error"
    assert "Container exited 1" in results_payloads[0]["payload"]["error"]


def test_handle_model_runner_request_tags_docker_stage_timings_with_the_format(mocker, runner_svc):
    """Both formats report the same de-lumping of execution_ms, so the breakdown
    has to say which format produced it."""
    mocker.patch.object(
        runner_svc, "_fetch_executable_info",
        return_value={"executable": {"format": "docker", "image_uri": "img:1.0",
                                     "execution_command": [], "env_vars": {}}},
    )
    mocker.patch("executable_runners.service._run_container",
                 return_value=({"result": 1.0}, {"exec_ms": 5}))

    runner_svc.handle_model_runner_request(
        {"message": "run", "payload": {"run_id": "r", "executable_id": "edes-cgm", "inputs": {}}})

    payload = _published_payloads(runner_svc, "executable.runner.results")[0]["payload"]
    assert payload["stage_timings"] == {"exec_ms": 5, "format": "docker"}


# ── Format dispatch (documentation/v4/executable-formats.md §5) ───────────────

def test_handle_model_runner_request_dispatches_to_the_sbml_runner(mocker, runner_svc):
    mocker.patch.object(
        runner_svc, "_fetch_executable_info",
        return_value={
            "executable_id": "mini-decay",
            "executable": {"format": "sbml", "image_uri": None,
                           "sbml": {"document": "<sbml/>", "checksum": "sha256:abc"}},
        },
    )
    run_sbml = mocker.patch("executable_runners.service.run_sbml",
                            return_value=({"a": 1.0}, {"format": "sbml", "cache_hit": 1}))
    container = mocker.patch("executable_runners.service._run_container")

    runner_svc.handle_model_runner_request(
        {"message": "run", "payload": {"run_id": "r1", "executable_id": "mini-decay",
                                       "inputs": {"decay_rate": 0.1}}})

    container.assert_not_called()
    spec, inputs = run_sbml.call_args[0]
    assert spec["checksum"] == "sha256:abc"
    assert inputs == {"decay_rate": 0.1}
    assert run_sbml.call_args[1]["executable_id"] == "mini-decay"
    # The RPC that carried the document is this format's deployment cost.
    assert run_sbml.call_args[1]["artifact_fetch_ms"] >= 0

    payload = _published_payloads(runner_svc, "executable.runner.results")[0]["payload"]
    assert payload["status"] == "ok"
    assert payload["outputs"] == {"a": 1.0}
    assert payload["stage_timings"]["format"] == "sbml"


def test_handle_model_runner_request_rejects_an_unknown_format(mocker, runner_svc):
    mocker.patch.object(
        runner_svc, "_fetch_executable_info",
        return_value={"executable": {"format": "wasm"}},
    )
    runner_svc.handle_model_runner_request(
        {"message": "run", "payload": {"run_id": "r2", "executable_id": "x", "inputs": {}}})

    payload = _published_payloads(runner_svc, "executable.runner.results")[0]["payload"]
    assert payload["status"] == "error"
    assert "unknown format 'wasm'" in payload["error"]


def test_sbml_run_without_libroadrunner_fails_with_a_clear_message(monkeypatch):
    """The sbml import is lazy on purpose: a runner built without libroadrunner
    still serves docker executables, and an sbml run says exactly what is missing."""
    import sys
    from executable_runners import sbml_utils

    monkeypatch.setitem(sys.modules, "roadrunner", None)
    sbml_utils.clear_cache()
    with pytest.raises(RuntimeError, match="libroadrunner is not installed"):
        sbml_utils.run_sbml(
            {"document": "<sbml/>", "outputs": [{"name": "a", "selection": "[A]"}]},
            {}, executable_id="mini",
        )


# ── _fetch_executable_info: executable_id guard (never run a foreign model's image) ─────

def test_fetch_executable_info_rejects_mismatched_model_id(mocker, runner_svc):
    """The correlated reply belongs to a *different* model → must raise, never
    return it (this is the scramble bug's backstop)."""
    mocker.patch.object(
        runner_svc, "request_response",
        return_value={"payload": {"executable_id": "edes-ogtt4-estimator", "image_uri": "y"}},
    )
    with pytest.raises(RuntimeError, match="requested"):
        runner_svc._fetch_executable_info("edes-cgm-estimator")


def test_fetch_executable_info_accepts_matching_model_id(mocker, runner_svc):
    mocker.patch.object(
        runner_svc, "request_response",
        return_value={"payload": {"executable_id": "edes-cgm-estimator", "image_uri": "y"}},
    )
    info = runner_svc._fetch_executable_info("edes-cgm-estimator")
    assert info["image_uri"] == "y"


def test_fetch_executable_info_propagates_timeout(mocker, runner_svc):
    """A missing reply must fail the lookup, not silently resolve to anything."""
    mocker.patch.object(runner_svc, "request_response", side_effect=TimeoutError("no reply"))
    with pytest.raises(TimeoutError):
        runner_svc._fetch_executable_info("edes-cgm-estimator")


# ── request_response: correlation correctness (the actual fix) ────────────────
#
# A fake AMQP connection drives the reply queue. It can deliver a *stale*,
# uncorrelated reply before the matching one — request_response must discard the
# stale message and return only the reply whose correlation_id matches.

class _FakeMethodFrame:
    def __init__(self, tag=1):
        self.delivery_tag = tag


class _FakeProps:
    def __init__(self, correlation_id):
        self.correlation_id = correlation_id


class _FakeDeclareOK:
    def __init__(self, queue):
        self.method = type("M", (), {"queue": queue})()


class _FakeChannel:
    def __init__(self, scripted):
        # scripted: list of (corr_spec, body_dict); corr_spec == "MATCH" means
        # "use the correlation_id the service actually published".
        self._scripted = list(scripted)
        self._on_response = None
        self.published = []

    def queue_declare(self, queue="", exclusive=False, durable=False):
        return _FakeDeclareOK(queue or "amq.gen-cb")

    def basic_qos(self, prefetch_count=1):
        pass

    def basic_consume(self, queue, on_message_callback):
        self._on_response = on_message_callback

    def basic_publish(self, exchange, routing_key, body, properties):
        self.published.append((routing_key, body, properties))

    def basic_ack(self, tag):
        pass


class _FakeConn:
    def __init__(self, channel):
        self._ch = channel
        self.closed = False

    def channel(self):
        return self._ch

    def process_data_events(self, time_limit=0.5):
        ch = self._ch
        if ch._scripted and ch._on_response is not None:
            corr_spec, body = ch._scripted.pop(0)
            corr = ch.published[-1][2].correlation_id if corr_spec == "MATCH" else corr_spec
            ch._on_response(ch, _FakeMethodFrame(), _FakeProps(corr),
                            json.dumps(body).encode())

    def close(self):
        self.closed = True


def test_request_response_ignores_stale_reply_and_matches_correlation(mocker, runner_svc):
    import shared.messaging as messaging
    ch = _FakeChannel([
        ("stale-other-corr-id",
         {"message": "executable_manager_response", "payload": {"executable_id": "wrong", "image_uri": "BAD"}}),
        ("MATCH",
         {"message": "executable_manager_response", "payload": {"executable_id": "edes-cgm-estimator", "image_uri": "GOOD"}}),
    ])
    conn = _FakeConn(ch)
    mocker.patch.object(messaging.pika, "BlockingConnection", return_value=conn)

    resp = runner_svc.request_response(
        "executable.manager.request",
        {"message": "get_executable", "payload": {"executable_id": "edes-cgm-estimator"}},
        timeout=2.0,
    )
    assert resp["payload"]["executable_id"] == "edes-cgm-estimator"
    assert resp["payload"]["image_uri"] == "GOOD"
    assert conn.closed is True


def test_request_response_raises_timeout_when_no_correlated_reply(mocker, runner_svc):
    import shared.messaging as messaging
    ch = _FakeChannel([
        ("stale-only", {"message": "executable_manager_response", "payload": {"executable_id": "wrong"}}),
    ])
    conn = _FakeConn(ch)
    mocker.patch.object(messaging.pika, "BlockingConnection", return_value=conn)

    with pytest.raises(TimeoutError):
        runner_svc.request_response(
            "executable.manager.request",
            {"message": "get_executable", "payload": {"executable_id": "edes-cgm-estimator"}},
            timeout=0.3,
        )


def test_request_response_rejects_unpermitted_request_queue(runner_svc):
    """Zero-trust still applies to the request leg of the RPC."""
    from shared.messaging import RegistryViolation
    with pytest.raises(RegistryViolation):
        runner_svc.request_response("user.executable.request", {"message": "x", "payload": {}})
