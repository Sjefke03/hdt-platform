import base64
import binascii
import hashlib
import uuid
from typing import Optional

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from shared.orm_models import (
    BaseRepository,
    DataType, Executable, ExecutableTerm, ExecutableVersion, Notifiable,
    Service, ServiceExecutable, ServiceExecutableContract, ServiceTrigger, ServiceVersion, Term,
    ValueTerm,
)


# Keys of the sbml spec that carry the document itself. They are split off from the
# rest of the spec on upload: the document goes to its own `artifact_document`
# column (and its sha256 to `artifact_checksum`), the remainder — simulation,
# parameters, derived, outputs, provenance — to `artifact`.
_SBML_DOCUMENT_KEYS = ("document", "document_base64", "document_path")


def _resolve_sbml_artifact(spec: dict) -> tuple:
    """Split an `executable.sbml` spec into (artifact, document, checksum).

    The document arrives inline or base64-encoded; `document_path` is the
    uploader's shorthand and must already have been resolved into one of those by
    the time a manifest reaches storage — a path means nothing to a runner
    replica, which is the whole reason the document is stored in the database.

    A declared `checksum` is *verified*, not trusted: an upload whose bytes do not
    match what the manifest claims is rejected here rather than quietly serving a
    different model than the manifest documents.
    """
    if not isinstance(spec, dict) or not spec:
        raise ValueError("manifest declares format 'sbml' but carries no executable.sbml spec")

    inline = spec.get("document")
    encoded = spec.get("document_base64")
    if inline and encoded:
        raise ValueError("executable.sbml declares both document and document_base64")
    if inline:
        document = inline
    elif encoded:
        try:
            document = base64.b64decode(encoded, validate=True).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"executable.sbml.document_base64 is not valid base64 UTF-8: {exc}")
    elif spec.get("document_path"):
        raise ValueError(
            "executable.sbml.document_path must be resolved to an inline document "
            "before upload — the runners have no filesystem to resolve it against"
        )
    else:
        raise ValueError("executable.sbml declares no document")

    if not document.strip():
        raise ValueError("executable.sbml document is empty")

    provenance = spec.get("provenance") or {}
    if not provenance.get("license"):
        # §8: the model travels inside the platform, so its licence has to travel
        # with it. No licence, no upload.
        raise ValueError(
            "format 'sbml' requires provenance.license — the model document is "
            "distributed with the platform and its licence travels with it"
        )

    checksum = "sha256:" + hashlib.sha256(document.encode("utf-8")).hexdigest()
    declared = spec.get("checksum")
    if declared and declared != checksum:
        raise ValueError(
            f"executable.sbml.checksum mismatch: manifest declares {declared}, "
            f"document hashes to {checksum}"
        )

    artifact = {k: v for k, v in spec.items() if k not in _SBML_DOCUMENT_KEYS and k != "checksum"}
    return artifact, document, checksum


class ExecutableRepository(BaseRepository):

    def _fetch_terms_for_executable(self, session, executable_id: uuid.UUID) -> list:
        # data_type lives on value_term (§1 / C2); LEFT JOIN so a conceptual I/O term
        # (e.g. a parameter bundle) still appears in the contract, with data_type = None.
        rows = (
            session.query(ExecutableTerm, Term, DataType)
            .join(Term, Term.id == ExecutableTerm.term_id)
            .outerjoin(ValueTerm, ValueTerm.term_id == Term.id)
            .outerjoin(DataType, DataType.id == ValueTerm.data_type_id)
            .filter(ExecutableTerm.executable_id == executable_id)
            .all()
        )
        definitions = []
        for dmt, t, dt in rows:
            defn = {
                "ontology_term_code": t.code,
                "type": dmt.io_type,
                "required": dmt.is_required,
                "name": t.display_name,
                "data_type": dt.name if dt else None,
            }
            attrs = t.attributes or {}
            if attrs.get("unit"):
                defn["unit"] = attrs["unit"]
            definitions.append(defn)
        return definitions

    def upsert_executable(self, manifest: dict) -> str:
        model_id_slug = manifest["executable_id"]
        description = manifest.get("description", "")
        # The executable (Docker image) may arrive as a nested `executable` object
        # (preferred) or via legacy top-level fields — accept either.
        executable = manifest.get("executable") or {}
        fmt = executable.get("format") or "docker"
        image_uri = executable.get("image_uri") or manifest.get("image_uri", "")
        execution_command = executable.get("execution_command") or manifest.get("execution_command", [])
        env_vars = executable.get("env_vars") if executable.get("env_vars") is not None else manifest.get("env_vars")
        definitions = manifest.get("definitions", [])

        # Format-specific artifact. The document and its checksum live in their own
        # columns; the rest of the spec is stored as-is so a runner can bind and
        # simulate without consulting the original manifest.
        artifact = artifact_document = artifact_checksum = None
        if fmt == "sbml":
            artifact, artifact_document, artifact_checksum = _resolve_sbml_artifact(
                executable.get("sbml") or {}
            )
            image_uri = None
        elif fmt == "docker":
            if not image_uri:
                raise ValueError("format 'docker' requires an image_uri")
        else:
            raise ValueError(f"unknown executable format '{fmt}' (expected 'docker' or 'sbml')")

        with self._session() as s:
            # 1. Upsert executable
            stmt = (
                insert(Executable)
                .values(name=model_id_slug, description=description)
                .on_conflict_do_update(
                    index_elements=["name"],
                    set_={"description": description},
                )
                .returning(Executable.id)
            )
            executable_id = s.execute(stmt).fetchone().id

            # 2. Deactivate existing versions; insert new active version
            s.query(ExecutableVersion).filter_by(executable_id=executable_id).update({"is_active": False})
            stmt = (
                insert(ExecutableVersion)
                .values(
                    executable_id=executable_id,
                    format=fmt,
                    image_uri=image_uri,
                    is_active=True,
                    execution_command=execution_command if execution_command else None,
                    env_vars=env_vars,
                    artifact=artifact,
                    artifact_document=artifact_document,
                    artifact_checksum=artifact_checksum,
                )
                .returning(ExecutableVersion.id)
            )
            executable_version_id = s.execute(stmt).fetchone().id

            # 3. Upsert executable_term rows at model level
            for defn in definitions:
                code = defn.get("ontology_term_code") or defn.get("code", "")
                raw_io = defn.get("type", "INPUT").upper()
                io_type = raw_io if raw_io in ("INPUT", "OUTPUT") else "OUTPUT"
                is_required = bool(defn.get("required", True))

                term = s.query(Term).filter_by(code=code).first()
                if term is None:
                    print(f"[executable_manager] term '{code}' not in ontology — skipping", flush=True)
                    continue
                # A STRUCTURAL panel (e.g. the OGTT, SNOMED 113076002) is a valid model
                # INPUT: the platform hands the model the whole grouped observation as one
                # nested object and the model inspects its members. (Output IO stays on
                # concrete OBSERVABLE/CONCEPT terms.)

                stmt = (
                    insert(ExecutableTerm)
                    .values(
                        executable_id=executable_id,
                        term_id=term.id,
                        io_type=io_type,
                        is_required=is_required,
                        output_name=defn.get("name"),
                    )
                    .on_conflict_do_update(
                        index_elements=["executable_id", "term_id", "io_type"],
                        set_={"is_required": is_required, "output_name": defn.get("name")},
                    )
                )
                s.execute(stmt)

            s.commit()
        return str(executable_version_id)

    @staticmethod
    def _executable_payload(dm, dmv, definitions: list) -> dict:
        """The answer shape every reader of an executable sees.

        Docker executables answer exactly as they always did, with `format` added;
        an sbml executable additionally carries its whole spec under
        `executable.sbml` **with the document inlined**, because the runner has no
        second channel to fetch it through — one RPC must hand it everything it
        needs to compile and run."""
        fmt = dmv.format or "docker"
        executable = {
            "image_uri": dmv.image_uri,
            "execution_command": dmv.execution_command or [],
            "env_vars": dmv.env_vars,
            "format": fmt,
        }
        if fmt != "docker":
            executable["sbml"] = {
                **(dmv.artifact or {}),
                "document": dmv.artifact_document,
                "checksum": dmv.artifact_checksum,
            }
        return {
            "executable_id": dm.name,
            "description": dm.description,
            # executable (the runnable artifact) as a clearly-named object; flat keys
            # kept for backward compatibility with existing readers.
            "executable": executable,
            "image_uri": dmv.image_uri,
            "execution_command": dmv.execution_command or [],
            "env_vars": dmv.env_vars,
            "definitions": definitions,
        }

    def get_executable(self, executable_id: str) -> Optional[dict]:
        with self._session() as s:
            row = (
                s.query(Executable, ExecutableVersion)
                .join(ExecutableVersion, (ExecutableVersion.executable_id == Executable.id) & ExecutableVersion.is_active)
                .filter(Executable.name == executable_id)
                .first()
            )
            if row is None:
                return None
            dm, dmv = row
            definitions = self._fetch_terms_for_executable(s, dm.id)
        return self._executable_payload(dm, dmv, definitions)

    def list_executables(self) -> list:
        with self._session() as s:
            rows = (
                s.query(Executable, ExecutableVersion)
                .join(ExecutableVersion, (ExecutableVersion.executable_id == Executable.id) & ExecutableVersion.is_active)
                .order_by(Executable.name)
                .all()
            )
            result = []
            for dm, dmv in rows:
                definitions = self._fetch_terms_for_executable(s, dm.id)
                result.append(self._executable_payload(dm, dmv, definitions))
        return result

    def upsert_service(self, manifest: dict) -> str:
        service_id_slug = manifest["service_id"]
        description = manifest.get("description", "")
        version = manifest["version"]
        workflow_definition = manifest.get("workflow_definition")

        with self._session() as s:
            # 0. Versions are immutable: reject a version_tag that already exists
            dup = (
                s.query(ServiceVersion)
                .join(Service, Service.id == ServiceVersion.service_id)
                .filter(Service.name == service_id_slug,
                        ServiceVersion.version_tag == version)
                .first()
            )
            if dup is not None:
                raise ValueError(
                    f"service '{service_id_slug}' already has version '{version}'; "
                    f"versions are immutable — bump the version instead"
                )

            # 1. Upsert service
            stmt = (
                insert(Service)
                .values(name=service_id_slug, description=description)
                .on_conflict_do_update(
                    index_elements=["name"],
                    set_={"description": description},
                )
                .returning(Service.id)
            )
            service_id = s.execute(stmt).fetchone().id

            # 2. Deactivate old versions; insert new active version
            # (plain insert: the (service_id, version_tag) unique constraint is the
            # race backstop — a concurrent duplicate raises IntegrityError)
            s.query(ServiceVersion).filter_by(service_id=service_id).update({"is_active": False})
            stmt = (
                insert(ServiceVersion)
                .values(
                    service_id=service_id,
                    version_tag=version,
                    is_active=True,
                    workflow_definition=workflow_definition,
                )
                .returning(ServiceVersion.id)
            )
            service_version_id = s.execute(stmt).fetchone().id

            # 3. Wire up pipeline steps from workflow_definition
            if workflow_definition:
                steps = workflow_definition.get("steps") or {}
                for step_order, (step_name, step) in enumerate(steps.items()):
                    run_ref = step.get("run", "")
                    executable_name = run_ref.partition(":")[0]
                    if not executable_name:
                        continue

                    row = (
                        s.query(Executable, ExecutableVersion)
                        .join(ExecutableVersion,
                              (ExecutableVersion.executable_id == Executable.id) & ExecutableVersion.is_active)
                        .filter(Executable.name == executable_name)
                        .first()
                    )
                    if row is None:
                        print(f"[executable_manager] upsert_service: model '{executable_name}' "
                              f"not found — skipping step '{step_name}'", flush=True)
                        continue
                    dm, dmv = row

                    # Contract must exist before service_executable (trigger trg_service_executable_contract)
                    stmt = (
                        insert(ServiceExecutableContract)
                        .values(service_id=service_id, executable_id=dm.id)
                        .on_conflict_do_nothing()
                    )
                    s.execute(stmt)

                    stmt = (
                        insert(ServiceExecutable)
                        .values(
                            service_version_id=service_version_id,
                            executable_version_id=dmv.id,
                            step_order=step_order,
                        )
                        .on_conflict_do_update(
                            index_elements=["service_version_id", "step_order"],
                            set_={"executable_version_id": dmv.id},
                        )
                    )
                    s.execute(stmt)

            # 4. Persist declared observation triggers — workflow inputs flagged
            #    with `trigger` in the manifest. Enrollment materialises these into
            #    the auto-run listeners derived from these triggers. A trigger is either:
            #      true                                            → SINGLE_TERM (fire on the input's term)
            #      {"type":"group_complete","panel":"HDT-LAB-…"}   → GROUP_COMPLETE (fire on panel completeness)
            if workflow_definition:
                seen_panels: set = set()
                for inp in (workflow_definition.get("inputs") or {}).values():
                    if not isinstance(inp, dict) or not inp.get("trigger"):
                        continue
                    trig = inp.get("trigger")

                    if isinstance(trig, dict) and str(trig.get("type", "")).lower() == "group_complete":
                        panel_code = trig.get("panel") or inp.get("ontologyTermCode")
                        if not panel_code or panel_code in seen_panels:
                            continue
                        panel = s.query(Term).filter_by(code=panel_code).first()
                        if panel is None:
                            print(f"[executable_manager] upsert_service: trigger panel "
                                  f"'{panel_code}' not in ontology — skipping", flush=True)
                            continue
                        seen_panels.add(panel_code)
                        s.execute(
                            insert(ServiceTrigger).values(
                                service_version_id=service_version_id,
                                term_id=None,
                                condition_type="GROUP_COMPLETE",
                                panel_term_id=panel.id,
                            )
                        )
                        continue

                    code = inp.get("ontologyTermCode")
                    if not code:
                        continue
                    term = s.query(Term).filter_by(code=code).first()
                    if term is None:
                        print(f"[executable_manager] upsert_service: trigger term '{code}' "
                              f"not in ontology — skipping", flush=True)
                        continue
                    s.execute(
                        insert(ServiceTrigger)
                        .values(service_version_id=service_version_id, term_id=term.id,
                                condition_type="SINGLE_TERM")
                        .on_conflict_do_nothing(index_elements=["service_version_id", "term_id"])
                    )

            # 5. Materialise service-scoped notifiables — workflow OUTPUTS carrying a
            #    `notification` block in the manifest. Scope is the service (not the
            #    version) so a user's user_notifiable opt-in survives version bumps: the
            #    upsert key (service_id, term_id, condition_type) updates the same row in
            #    place, preserving its id. Notifiables for this service no longer declared
            #    are deleted (CASCADE removes any dangling user_notifiable overrides).
            _VALID_CONDS = {"PRESENT", "THRESHOLD_GT", "THRESHOLD_LT"}
            declared_keys: set = set()
            if workflow_definition:
                for out in (workflow_definition.get("outputs") or {}).values():
                    if not isinstance(out, dict):
                        continue
                    notif = out.get("notification")
                    code = out.get("ontologyTermCode")
                    if not isinstance(notif, dict) or not code:
                        continue
                    term = s.query(Term).filter_by(code=code).first()
                    if term is None:
                        print(f"[executable_manager] upsert_service: notification term '{code}' "
                              f"not in ontology — skipping", flush=True)
                        continue
                    cond = str(notif.get("condition_type", "PRESENT")).upper()
                    if cond not in _VALID_CONDS:
                        cond = "PRESENT"
                    threshold = notif.get("threshold") if cond != "PRESENT" else None
                    message = notif.get("message") or ""
                    if not message:
                        print(f"[executable_manager] upsert_service: notification for '{code}' "
                              f"has no message — skipping", flush=True)
                        continue
                    s.execute(
                        insert(Notifiable)
                        .values(
                            service_id=service_id,
                            term_id=term.id,
                            condition_type=cond,
                            threshold=threshold,
                            message=message,
                            display_name=notif.get("display_name"),
                            enabled_by_default=bool(notif.get("enabled_by_default", True)),
                        )
                        .on_conflict_do_update(
                            index_elements=["service_id", "term_id", "condition_type"],
                            set_={
                                "threshold": threshold,
                                "message": message,
                                "display_name": notif.get("display_name"),
                                "enabled_by_default": bool(notif.get("enabled_by_default", True)),
                            },
                        )
                    )
                    declared_keys.add((term.id, cond))

            # Prune notifiables for this service that are no longer declared.
            for nf in s.query(Notifiable).filter_by(service_id=service_id).all():
                if (nf.term_id, nf.condition_type) not in declared_keys:
                    s.delete(nf)

            s.commit()
        return str(service_version_id)

    def list_services(self) -> list:
        with self._session() as s:
            rows = (
                s.query(Service, ServiceVersion)
                .join(ServiceVersion, (ServiceVersion.service_id == Service.id) & ServiceVersion.is_active)
                .order_by(Service.name)
                .all()
            )
            return [
                {
                    "service_id": str(svc.id),
                    "name": svc.name,
                    "description": svc.description,
                    "version_id": str(sv.id),
                    "version_tag": sv.version_tag,
                    "workflow_definition": sv.workflow_definition,
                }
                for svc, sv in rows
            ]
