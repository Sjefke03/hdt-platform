import uuid

import management_api.state as _state


def _request(producer, timeout: float, error_default: dict):
    """Fire a correlated management-plane request and block for its reply.

    Uses the shared CorrelationRegistry (the same matching logic user_api uses);
    returns a copy of error_default if no correlated reply arrives in `timeout`.
    """
    corr_id = str(uuid.uuid4())[:8]
    event = _state._registry.register(corr_id)
    producer(corr_id)
    event.wait(timeout=timeout)
    result = _state._registry.take(corr_id)
    return result if result is not None else dict(error_default)


def _mgmt_request(message: str, payload: dict):
    return _request(
        lambda cid: _state._service_instance.produce_management_api_request(
            message, {**payload, "correlation_id": cid}),
        timeout=5.0, error_default={"error": "timeout"})


def _ontology_request(message: str, payload: dict):
    return _request(
        lambda cid: _state._service_instance.produce_management_ontology_request(
            message, {**payload, "correlation_id": cid}),
        timeout=3.0, error_default={"data": [], "error": "timeout"})


def _executable_manager_request(message: str, payload: dict):
    return _request(
        lambda cid: _state._service_instance.produce_management_executable_request(
            message, {**payload, "correlation_id": cid}),
        timeout=3.0, error_default={"data": None, "error": "timeout"})


def _service_upload_request(service_manifest: dict):
    # Synchronous service upload: wait for executable_manager's verdict so the HTTP
    # response can report duplicate-version rejection (versions are immutable).
    # upsert touches several tables; allow more time than the query bridges.
    return _request(
        lambda cid: _state._service_instance.produce_management_service_upload(
            service_manifest, correlation_id=cid),
        timeout=10.0, error_default={"status": "error", "error": "timeout"})
