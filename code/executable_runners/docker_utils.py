import io
import json
import os
import tarfile
import time

import docker

# When executable_runners uses the host Docker socket (DinD), the host Docker daemon
# cannot resolve "executable_registry" (underscore = invalid Docker reference hostname).
# EXECUTABLE_REGISTRY_HOST lets docker-compose inject the host-accessible registry address.
_EXECUTABLE_REGISTRY_HOST = os.environ.get("EXECUTABLE_REGISTRY_HOST", "")


def _remap_image_uri(image_uri: str) -> str:
    """Replace the registry prefix in an image URI with EXECUTABLE_REGISTRY_HOST."""
    if not _EXECUTABLE_REGISTRY_HOST:
        return image_uri
    slash = image_uri.find("/")
    return f"{_EXECUTABLE_REGISTRY_HOST}{image_uri[slash:]}" if slash != -1 else image_uri


def _make_dir_tar(dirname: str) -> io.BytesIO:
    """Return a tar stream containing a single empty directory entry."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name=dirname)
        info.type = tarfile.DIRTYPE
        info.mode = 0o755
        tar.addfile(info)
    buf.seek(0)
    return buf


def _run_container(image_uri: str, execution_command: list, env_vars: dict, input_payload: dict, timeout: int = 300) -> tuple:
    """
    1. Create container from image_uri.
    2. Copy input_payload as /data/input.json into the container via put_archive.
    3. Start container, wait for completion.
    4. Extract /data/output.json via get_archive.
    5. Return (parsed_output_dict, stage_timings).

    Uses Docker Python SDK + put_archive/get_archive so no volume mounts are needed.
    Works correctly when executable_runners itself runs inside Docker (DinD via socket).

    `stage_timings` de-lumps the single execution_ms the caller records into the concrete
    stages a run passes through — image resolve/pull + container create/start (the
    "deployment overhead") vs the model's own compute (exec) vs IO injection/extraction —
    so the empirical study can attribute wall-clock to deployment vs compute.
    """
    client = docker.from_env()
    stages: dict = {}

    def _mark(key, t0):
        stages[key] = int((time.perf_counter() - t0) * 1000)

    input_bytes = json.dumps(input_payload).encode()

    # Build a tar containing input.json so we can inject it with put_archive
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w") as tar:
        info = tarfile.TarInfo(name="input.json")
        info.size = len(input_bytes)
        tar.addfile(info, io.BytesIO(input_bytes))
    tar_buf.seek(0)

    t0 = time.perf_counter()
    try:
        client.images.get(image_uri)
        _mark("image_check_ms", t0)
        stages["image_pull_ms"] = 0
    except docker.errors.ImageNotFound:
        _mark("image_check_ms", t0)
        print(f"[executable_runners] pulling {image_uri} ...", flush=True)
        t0 = time.perf_counter()
        client.images.pull(image_uri)
        _mark("image_pull_ms", t0)

    t0 = time.perf_counter()
    container = client.containers.create(
        image_uri,
        command=execution_command or None,
        environment=env_vars or {},
    )
    _mark("create_ms", t0)
    try:
        # Ensure /data exists in the container before copying into it
        t0 = time.perf_counter()
        container.put_archive("/", _make_dir_tar("data"))
        container.put_archive("/data", tar_buf)
        _mark("io_put_ms", t0)

        t0 = time.perf_counter()
        container.start()
        _mark("start_ms", t0)

        t0 = time.perf_counter()
        result = container.wait(timeout=timeout)
        _mark("exec_ms", t0)

        if result["StatusCode"] != 0:
            logs = container.logs(stderr=True).decode(errors="replace")
            raise RuntimeError(logs.strip() or f"Container exited {result['StatusCode']}")

        # Extract output.json from container
        t0 = time.perf_counter()
        bits, _ = container.get_archive("/data/output.json")
        out_tar = io.BytesIO(b"".join(bits))
        with tarfile.open(fileobj=out_tar) as tar:
            member = tar.getmember("output.json")
            parsed = json.load(tar.extractfile(member))
        _mark("io_get_ms", t0)
        return parsed, stages
    except KeyError:
        raise RuntimeError("Container did not produce /data/output.json")
    finally:
        try:
            container.remove(force=True)
        except Exception:
            pass
