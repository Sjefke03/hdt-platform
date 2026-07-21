"""
Tests for shared/messaging.py:
- BaseService registry validation
- @produces decorator (schema validation + _publish calls)
- @consumes decorator (attribute marking)
- _queue_schema helper
"""
import pytest
from shared.messaging import (
    BaseService, produces, consumes,
    RegistryViolation, _queue_schema,
)
from nudger.service import NudgerService
from user_api.service import UserApiService
from orchestrator.service import OrchestratorService


# ── Registry validation ───────────────────────────────────────────────────────

def test_valid_service_name_no_violation():
    svc = NudgerService(host="localhost")
    assert svc.SERVICE_NAME == "nudger"


def test_unknown_service_name_raises():
    class BadService(BaseService):
        SERVICE_NAME = "nonexistent_service"

    with pytest.raises(RegistryViolation, match="nonexistent_service"):
        BadService(host="localhost")


def test_empty_service_name_raises():
    class NoName(BaseService):
        pass

    with pytest.raises(ValueError, match="SERVICE_NAME"):
        NoName(host="localhost")


def test_produces_illegal_queue_raises():
    class BadProducer(BaseService):
        SERVICE_NAME = "nudger"

        @produces("some.illegal.queue")
        def send_something(self):
            return {"message": "x", "payload": None}

    with pytest.raises(RegistryViolation, match="some.illegal.queue"):
        BadProducer(host="localhost")


def test_consumes_illegal_queue_raises():
    class BadConsumer(BaseService):
        SERVICE_NAME = "nudger"

        @consumes("some.illegal.queue")
        def receive_something(self, msg):
            pass

    with pytest.raises(RegistryViolation, match="some.illegal.queue"):
        BadConsumer(host="localhost")


def test_user_api_initialises_cleanly():
    svc = UserApiService(host="localhost")
    assert svc.SERVICE_NAME == "user_api"


def test_orchestrator_initialises_cleanly():
    svc = OrchestratorService(host="localhost")
    assert svc.SERVICE_NAME == "orchestrator"


# ── _queue_schema helper ──────────────────────────────────────────────────────

def test_queue_schema_known_queue():
    from shared.schemas import UserApiRequest
    schema = _queue_schema("user.api.request")
    assert schema is UserApiRequest


def test_queue_schema_unknown_queue():
    assert _queue_schema("totally.unknown.queue") is None


def test_queue_schema_queue_without_schema():
    # All registered queues have schemas in this project;
    # verify None is returned gracefully for a missing queue name.
    result = _queue_schema("does.not.exist")
    assert result is None


# ── @produces decorator ───────────────────────────────────────────────────────

def test_produces_calls_publish_on_valid_payload(mocker):
    svc = NudgerService(host="localhost")
    mocker.patch.object(svc, "_publish")

    svc.produce_user_nudger_request()

    svc._publish.assert_called_once()
    queue, payload = svc._publish.call_args[0]
    assert queue == "user.nudger.request"
    assert "message" in payload


def test_produces_raises_on_invalid_schema(mocker):
    """Returning a payload that fails schema validation raises ValueError."""
    class BadNudger(BaseService):
        SERVICE_NAME = "nudger"

        @produces("user.nudger.request")
        def send_bad(self):
            return {"message": "x", "payload": 12345}  # payload must be dict, not int

    svc = BadNudger(host="localhost")
    mocker.patch.object(svc, "_publish")
    with pytest.raises(ValueError, match="schema validation"):
        svc.send_bad()


def test_produces_none_return_skips_publish(mocker):
    class SilentNudger(BaseService):
        SERVICE_NAME = "nudger"

        @produces("user.nudger.request")
        def send_nothing(self):
            return None

    svc = SilentNudger(host="localhost")
    mocker.patch.object(svc, "_publish")
    svc.send_nothing()
    svc._publish.assert_not_called()


# ── @consumes decorator ───────────────────────────────────────────────────────

def test_consumes_sets_queue_attribute():
    @consumes("user.api.response")
    def handler(self, msg):
        pass

    assert handler._consumes_queue == "user.api.response"


def test_produces_sets_queue_attribute():
    @produces("user.api.request")
    def sender(self):
        return {"message": "x", "payload": None}

    assert sender._produces_queue == "user.api.request"
