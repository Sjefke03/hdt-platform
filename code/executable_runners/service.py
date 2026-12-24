import os
import threading
import time
import uuid

from shared.messaging import BaseService, produces, consumes, field
from executable_runners.docker_utils import _remap_image_uri, _run_container, _make_dir_tar
from executable_runners.sbml_utils import run_sbml

# Liveness heartbeat cadence. An idle runner sends no busy/free events, so it must
# re-announce itself periodically or the management plane would mark it inactive.
_HEARTBEAT_INTERVAL_S = float(os.environ.get("HEARTBEAT_INTERVAL_S", "10"))


class ExecutableRunnersService(BaseService):
    SERVICE_NAME = "executable_runners"

    def __init__(self, host: str, user: str = "guest", password: str = "guest"):
        super().__init__(host, user, password)
        # Stable per-instance identity (Docker sets a unique HOSTNAME per scaled container;
        # uuid fallback for bare runs). Sent on every status message so runner_state tracks
        # each instance instead of collapsing them into one "unknown" row.
        self._runner_id = os.environ.get("HOSTNAME") or uuid.uuid4().hex[:12]
        self._status = "free"          # current liveness status, re-published by the heartbeat
        self._stop_heartbeat = None

    def _fetch_executable_info(self, executable_id: str, timeout: float = 5.0) -> dict:
        """Fetch model metadata from executable_manager via a correlated request/response RPC.

        The reply is matched to this request by correlation_id (see
        BaseService.request_response), so a late or leftover answer for a
        *different* model can never be returned here — the bug that previously
        scrambled model→image lookups under bursts of concurrent runs.
        """
        resp = self.request_response(
            "executable.manager.request",
            {"message": "get_executable", "payload": {"executable_id": executable_id}},
            timeout=timeout,
        )
        info = resp.get("payload") or {}

        # Belt-and-suspenders: get_executable echoes the executable_id it resolved, so verify
        # the answer is for the model we asked about before any container runs.
        resolved_id = info.get("executable_id")
        if resolved_id and resolved_id != executable_id:
            raise RuntimeError(
                f"executable_manager returned info for '{resolved_id}' but '{executable_id}' was requested"
            )
        return info

    @produces("executable.runner.results")
    def produce_model_runner_results(self, run_id, executable_id, outputs, status, error, execution_ms,
                                     stage_timings=None):
        return {"message": "results", "payload": {
            "run_id": run_id, "executable_id": executable_id,
            "outputs": outputs, "status": status, "error": error,
            "execution_ms": execution_ms,
            "stage_timings": stage_timings,   # per-stage ms breakdown of execution_ms
        }}

    @produces("executable.runner.status")
    def produce_model_runner_status(self, status: str, extra: dict = None):
        self._status = status
        return {"message": "status", "payload": {
            "runner_id": self._runner_id, "status": status, **(extra or {}),
        }}

    @consumes("executable.runner.request")
    def handle_model_runner_request(self, msg):
        payload  = field(msg, "payload") or {}
        executable_id = payload.get("executable_id", "unknown")
        inputs   = payload.get("inputs", {})
        run_id   = payload.get("run_id", str(uuid.uuid4())[:8])

        self.produce_model_runner_status("busy", {"run_id": run_id, "executable_id": executable_id})

        start_ms = int(time.time() * 1000)
        outputs  = {}
        error    = None
        stage_timings = None

        try:
            fetch_t0 = time.perf_counter()
            model_info = self._fetch_executable_info(executable_id)
            # For an sbml executable this RPC also carries the model document, so its
            # duration is that format's "deployment" cost and is reported as such.
            artifact_fetch_ms = int((time.perf_counter() - fetch_t0) * 1000)
            if not model_info or model_info.get("status") == "not_found":
                raise RuntimeError(f"Model '{executable_id}' not found in executable_manager")

            # The executable arrives nested under `executable` (preferred) or via
            # legacy top-level keys — accept either. `format` selects the runner;
            # it is absent on every pre-format executable, which means docker.
            executable        = model_info.get("executable") or {}
            fmt               = executable.get("format") or model_info.get("format") or "docker"

            if fmt == "sbml":
                sbml_spec = executable.get("sbml") or {}
                print(
                    f"[executable_runners] run {run_id}: executable_id={executable_id} -> "
                    f"format=sbml checksum={sbml_spec.get('checksum')}",
                    flush=True,
                )
                outputs, stage_timings = run_sbml(
                    sbml_spec, inputs,
                    executable_id=executable_id,
                    artifact_fetch_ms=artifact_fetch_ms,
                )
            elif fmt == "docker":
                image_uri         = _remap_image_uri(executable.get("image_uri") or model_info.get("image_uri", ""))
                execution_command = executable.get("execution_command") or model_info.get("execution_command") or []
                env_vars          = executable.get("env_vars") if executable.get("env_vars") is not None else (model_info.get("env_vars") or {})

                if not image_uri:
                    raise RuntimeError(f"Model '{executable_id}' has no image_uri configured")

                # Resolved-reference log: makes any model→image drift obvious in the
                # logs and confirms the correlated lookup returned the right image.
                print(
                    f"[executable_runners] run {run_id}: executable_id={executable_id} -> "
                    f"image={image_uri} cmd={execution_command}",
                    flush=True,
                )

                outputs, stage_timings = _run_container(image_uri, execution_command, env_vars, inputs)
                # Tag the breakdown with the format so the two formats' stage
                # timings can be compared row by row without guessing.
                stage_timings = {**(stage_timings or {}), "format": "docker"}
            else:
                raise RuntimeError(
                    f"Model '{executable_id}' declares unknown format '{fmt}'"
                )
        except Exception as exc:
            error = str(exc)

        execution_ms = int(time.time() * 1000) - start_ms
        status = "error" if error else "ok"

        self.produce_model_runner_results(run_id, executable_id, outputs, status, error, execution_ms,
                                          stage_timings)
        self.produce_model_runner_status("free", {"run_id": run_id})

    def _heartbeat_loop(self):
        """Periodically re-announce this runner's current status so idle instances stay live
        in runner_state (liveness = last_heartbeat freshness). Publishes from a daemon thread
        via the dedicated thread-safe publisher channel."""
        while not self._stop_heartbeat.is_set():
            self._stop_heartbeat.wait(_HEARTBEAT_INTERVAL_S)
            if self._stop_heartbeat.is_set():
                break
            try:
                self.produce_model_runner_status(self._status)
            except Exception as exc:  # noqa: BLE001 — never let a heartbeat error kill the loop
                print(f"[executable_runners] heartbeat error: {exc}", flush=True)

    def run(self):
        self._connect()
        # Dedicated publisher channel so the heartbeat daemon can publish thread-safely
        # alongside the consumer thread's busy/free events (same pattern as the orchestrator).
        self._connect_publisher()
        self.produce_model_runner_status("free")  # initial liveness on startup
        self._stop_heartbeat = threading.Event()
        threading.Thread(target=self._heartbeat_loop, name="model-runner-heartbeat",
                         daemon=True).start()
        self._start_consuming()


if __name__ == "__main__":
    host = os.environ.get("RABBITMQ_HOST", "localhost")
    user = os.environ.get("RABBITMQ_USER", "guest")
    password = os.environ.get("RABBITMQ_PASS", "guest")
    svc = ExecutableRunnersService(host=host, user=user, password=password)
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
