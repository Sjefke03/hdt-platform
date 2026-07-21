"""Tests for nudger/service.py — NudgerService."""
import pytest
from nudger.service import NudgerService


def test_nudger_initialises():
    svc = NudgerService(host="localhost")
    assert svc.SERVICE_NAME == "nudger"


def test_produce_user_nudger_request_calls_publish(mocker):
    svc = NudgerService(host="localhost")
    mocker.patch.object(svc, "_publish")

    svc.produce_user_nudger_request()

    svc._publish.assert_called_once()
    queue, payload = svc._publish.call_args[0]
    assert queue == "user.nudger.request"
    assert payload["message"] == "requesting nudge history and enrollment data"


def test_handle_user_nudger_response_no_crash(mocker):
    svc = NudgerService(host="localhost")
    mocker.patch.object(svc, "_publish")

    # The handler is a no-op; ensure it doesn't raise
    svc.handle_user_nudger_response({"message": "nudge data", "payload": {"status": "ok"}})
    svc._publish.assert_not_called()


def test_handle_user_nudger_update_no_db_is_noop(mocker):
    # With no DB wired (module _db is None at import), the handler must not crash
    # and must not publish anything — nudges are written via the repository, not a queue.
    svc = NudgerService(host="localhost")
    mocker.patch.object(svc, "_publish")

    svc.handle_user_nudger_update({"message": "update", "payload": {
        "user_id": "user-001", "run_id": "r1", "outputs": {"X": {"present": True}},
    }})

    svc._publish.assert_not_called()


def test_handle_user_nudger_update_calls_generate_nudges(mocker):
    import nudger.service as svc_mod
    svc = NudgerService(host="localhost")
    fake_db = mocker.Mock()
    fake_db.generate_nudges.return_value = 1
    mocker.patch.object(svc_mod, "_db", fake_db)

    svc.handle_user_nudger_update({"message": "executable_run_result", "payload": {
        "user_id": "user-007", "run_id": "run-xyz",
        "outputs": {"HDT-ADVICE-REDUCE-CARBS": {"present": True}},
    }})

    fake_db.generate_nudges.assert_called_once_with(
        "user-007", {"HDT-ADVICE-REDUCE-CARBS": {"present": True}}, "run-xyz"
    )
