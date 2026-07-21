from shared.messaging import BaseService, produces, consumes, field
from shared.config import db_url_from_env, rabbit_creds_from_env
from shared.orm_models import get_engine, get_session_factory
from nudger.repository import NudgerRepository


_db: NudgerRepository = None


class NudgerService(BaseService):
    SERVICE_NAME = "nudger"

    @produces("user.nudger.request")
    def produce_user_nudger_request(self):
        return {"message": "requesting nudge history and enrollment data", "payload": {"status": "ok"}}

    @consumes("user.nudger.response")
    def handle_user_nudger_response(self, msg):
        # Has nudge data — perform nudge logic and deliver to user (terminal handler)
        pass

    @consumes("user.nudger.update")
    def handle_user_nudger_update(self, msg):
        # A model run finished: its outputs are in the payload. Evaluate the user's
        # effective notifiables against them and persist any matching nudges.
        payload = field(msg, "payload") or {}
        user_id = payload.get("user_id", "user-001")
        outputs = payload.get("outputs") or {}
        run_id  = payload.get("run_id")
        if _db is None:
            return
        try:
            n = _db.generate_nudges(user_id, outputs, run_id)
            if n:
                print(f"[nudger] wrote {n} nudge(s) for {user_id} (run {run_id})", flush=True)
        except Exception as exc:
            print(f"[nudger] generate_nudges failed for {user_id} (run {run_id}): {exc}",
                  flush=True)

    def run(self):
        self._connect()
        self._start_consuming()


if __name__ == "__main__":
    _db = NudgerRepository(get_session_factory(get_engine(db_url_from_env())))
    svc = NudgerService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
