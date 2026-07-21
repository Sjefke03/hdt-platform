from typing import Any, Dict, Optional

from shared.messaging import BaseService, produces, consumes, field
from shared.config import db_url_from_env, rabbit_creds_from_env
from shared.orm_models import get_engine, get_session_factory
from ontology_manager.repository import OntologyRepository


_db: OntologyRepository = None


class OntologyManagerService(BaseService):
    SERVICE_NAME = "ontology_manager"

    @produces("management.ontology.response")
    def produce_response(self, message: str = "ok", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {}}

    @consumes("management.ontology.request")
    def handle_request(self, msg):
        message = field(msg, "message")
        payload = field(msg, "payload") or {}
        corr_id = payload.get("correlation_id", "")

        try:
            if message == "list_ontologies":
                data = _db.list_ontologies()
                self.produce_response("list_ontologies", {"correlation_id": corr_id, "data": data})

            elif message == "create_ontology":
                row = _db.create_ontology(payload["name"])
                self.produce_response("create_ontology", {"correlation_id": corr_id, "data": row})

            elif message == "list_versions":
                data = _db.list_versions(payload["ontology_id"])
                self.produce_response("list_versions", {"correlation_id": corr_id, "data": data})

            elif message == "create_version":
                row = _db.create_version(
                    payload["ontology_id"],
                    payload["version_tag"],
                    payload.get("schema_payload"),
                )
                self.produce_response("create_version", {"correlation_id": corr_id, "data": row})

            elif message == "list_terms":
                data = _db.list_terms(payload["ontology_version_id"])
                self.produce_response("list_terms", {"correlation_id": corr_id, "data": data})

            elif message == "create_term":
                row = _db.create_term(
                    payload["ontology_version_id"],
                    payload["code"],
                    payload["data_type"],
                    payload.get("term_class", "OBSERVABLE"),
                    payload.get("display_name", ""),
                )
                self.produce_response("create_term", {"correlation_id": corr_id, "data": row})

            elif message == "upload_ontology":
                row = _db.upload_ontology(
                    payload["ontology_id"],
                    payload["version_tag"],
                    payload.get("description", ""),
                    payload.get("terms", []),
                    payload.get("relations", []),
                )
                self.produce_response("upload_ontology", {"correlation_id": corr_id, "data": row})

            elif message == "get_graph":
                data = _db.get_graph()
                self.produce_response("get_graph", {"correlation_id": corr_id, "data": data})

            elif message == "list_systems":
                data = _db.list_systems()
                self.produce_response("list_systems", {"correlation_id": corr_id, "data": data})

            elif message == "list_terms_for_system":
                data = _db.list_terms_for_system(
                    payload["system_id"],
                    payload.get("search"),
                    int(payload.get("limit", 50)),
                    int(payload.get("offset", 0)),
                )
                self.produce_response("list_terms_for_system", {"correlation_id": corr_id, "data": data})

            elif message == "get_term_relations":
                data = _db.get_term_relations(payload["term_id"])
                self.produce_response("get_term_relations", {"correlation_id": corr_id, "data": data})

            elif message == "get_version_by_tag":
                row = _db.get_version_by_tag(payload["version_tag"])
                if row is None:
                    self.produce_response("get_version_by_tag", {
                        "correlation_id": corr_id, "data": None,
                        "error": f"Ontology version '{payload['version_tag']}' not found",
                    })
                else:
                    self.produce_response("get_version_by_tag", {"correlation_id": corr_id, "data": row})

            else:
                self.produce_response("error", {"correlation_id": corr_id, "error": f"Unknown message: {message}"})

        except Exception as exc:
            print(f"[ontology_manager] Error handling {message}: {exc}")
            self.produce_response("error", {"correlation_id": corr_id, "error": str(exc)})

    def run(self):
        self._connect()
        self._start_consuming()


if __name__ == "__main__":
    _db = OntologyRepository(get_session_factory(get_engine(db_url_from_env())))
    svc = OntologyManagerService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
