import json
import uuid
from typing import Any, Optional

from sqlalchemy import func, or_, text
from sqlalchemy.dialects.postgresql import insert

from shared.orm_models import (
    BaseRepository,
    DataType, Ontology, OntologySystem, Relation, Term,
    ValueTerm, PanelTerm, PanelMember, UnitTerm, StructuralTerm,
)


class OntologyRepository(BaseRepository):

    def _resolve_data_type_id(self, session, name: str) -> uuid.UUID:
        non_types = {"INPUT", "OUTPUT", "DIAGNOSIS", "ADVICE"}
        normalized = (name or "CONCEPT").upper()
        if normalized in non_types:
            normalized = "CONCEPT"
        row = session.query(DataType).filter_by(name=normalized).first()
        if row:
            return row.id
        return session.query(DataType).filter_by(name="CONCEPT").first().id

    @staticmethod
    def _classify(t: dict) -> str:
        """Operational kind of an ontology-JSON term dict (§1 / R14): keyed off the term's
        declared `type`, falling back to its value `data_type`. Returns one of
        VALUE / PANEL / UNIT / STRUCTURAL, or CONCEPT for a conceptual-only term (which gets
        NO definition-table row — a SNOMED disorder, a QUDT quantity kind, a params bundle)."""
        ttype = (t.get("type") or "").upper()
        if ttype == "UNIT":
            return "UNIT"
        if ttype == "STRUCTURAL":
            return "STRUCTURAL"
        if ttype == "PANEL":
            return "PANEL"
        dtype = (t.get("data_type") or "CONCEPT").upper()
        if dtype in ("SCALAR", "TIME_SERIES", "CATEGORICAL", "BOOLEAN", "BUNDLE"):
            return "VALUE"
        return "CONCEPT"

    def _store_operational_kind(self, session, term_id, t, data_type_id, code, panels):
        """Place the term in its single operational definition table. VALUE/UNIT/STRUCTURAL are
        stored here; PANEL is deferred to the caller's 2nd pass (its members must resolve to
        value terms first). CONCEPT stores nothing. The one-kind-per-term rule is enforced by a
        DB constraint trigger."""
        kind = self._classify(t)
        if kind == "VALUE":
            session.execute(
                insert(ValueTerm).values(term_id=term_id, data_type_id=data_type_id)
                .on_conflict_do_update(index_elements=["term_id"],
                                       set_={"data_type_id": data_type_id})
            )
        elif kind == "UNIT":
            symbol = t.get("unit") or code
            session.execute(
                insert(UnitTerm).values(term_id=term_id, canonical_symbol=symbol)
                .on_conflict_do_update(index_elements=["term_id"],
                                       set_={"canonical_symbol": symbol})
            )
        elif kind == "STRUCTURAL":
            rkey = t.get("render_key") or code
            session.execute(
                insert(StructuralTerm).values(term_id=term_id, render_key=rkey)
                .on_conflict_do_update(index_elements=["term_id"],
                                       set_={"render_key": rkey})
            )
        elif kind == "PANEL":
            panels.append((term_id, t))

    def create_ontology(self, name: str) -> dict:
        with self._session() as s:
            stmt = (
                insert(Ontology)
                .values(name=name)
                .on_conflict_do_update(index_elements=["name"], set_={"name": name})
                .returning(Ontology.id, Ontology.name)
            )
            row = s.execute(stmt).fetchone()
            s.commit()
        return {"id": str(row.id), "name": row.name}

    def list_ontologies(self) -> list:
        with self._session() as s:
            rows = s.query(Ontology).order_by(Ontology.name).all()
            return [{"id": str(r.id), "name": r.name} for r in rows]

    def create_version(self, ontology_id: str, version_tag: str, schema_payload: Any) -> dict:
        with self._session() as s:
            stmt = (
                insert(OntologySystem)
                .values(ontology_id=uuid.UUID(ontology_id), name=version_tag, version=version_tag)
                .on_conflict_do_update(
                    index_elements=["name", "version"],
                    set_={"name": version_tag},
                )
                .returning(OntologySystem.id, OntologySystem.ontology_id, OntologySystem.version)
            )
            row = s.execute(stmt).fetchone()
            s.commit()
        return {
            "id": str(row.id),
            "ontology_id": str(row.ontology_id),
            "version_tag": row.version,
        }

    def list_versions(self, ontology_id: str) -> list:
        with self._session() as s:
            rows = (
                s.query(OntologySystem)
                .filter_by(ontology_id=uuid.UUID(ontology_id))
                .order_by(OntologySystem.created_at.desc())
                .all()
            )
            return [
                {"id": str(r.id), "ontology_id": str(r.ontology_id), "version_tag": r.version}
                for r in rows
            ]

    def create_term(self, ontology_version_id: str, code: str, data_type: str,
                    term_class: str = "OBSERVABLE", display_name: str = "") -> dict:
        with self._session() as s:
            data_type_id = self._resolve_data_type_id(s, data_type)
            stmt = (
                insert(Term)
                .values(
                    system_id=uuid.UUID(ontology_version_id),
                    code=code,
                    display_name=display_name or code,
                    term_class=term_class,
                )
                .returning(Term.id, Term.system_id, Term.code, Term.display_name)
            )
            row = s.execute(stmt).fetchone()
            # data_type lives on value_term (§1 / C2): a term carrying a value data_type
            # becomes a value_term. Conceptual data types (CONCEPT and the io-role aliases
            # INPUT/OUTPUT/DIAGNOSIS/ADVICE) resolve to CONCEPT and get no value_term.
            self._store_operational_kind(s, row.id, {"data_type": data_type},
                                         data_type_id, code, [])
            s.commit()
        return {
            "id": str(row.id),
            "ontology_version_id": str(row.system_id),
            "code": row.code,
            "display_name": row.display_name,
            "data_type": data_type,
            "term_class": term_class,
        }

    def _resolve_term_id(self, session, code: str, system_name: Optional[str],
                         default_system_id) -> Optional[uuid.UUID]:
        """Find a term id by code. When system_name is empty or names the system
        being uploaded, scope the lookup to default_system_id; otherwise resolve
        against the named system (latest version wins)."""
        if not system_name:
            row = session.query(Term.id).filter_by(
                system_id=default_system_id, code=code
            ).first()
            return row.id if row else None
        # "Latest release wins" for a named system: order by created_at (monotonic upload
        # order) rather than the version VARCHAR, which sorts lexicographically ("10.0" < "9.0").
        # A bound service/enrollment pins its own version and never reaches this path (R4).
        row = (
            session.query(Term.id)
            .join(OntologySystem, OntologySystem.id == Term.system_id)
            .filter(OntologySystem.name == system_name, Term.code == code)
            .order_by(OntologySystem.created_at.desc())
            .first()
        )
        return row.id if row else None

    def upload_ontology(self, ontology_id: str, version_tag: str,
                        description: str, terms: list,
                        relations: Optional[list] = None) -> dict:
        with self._session() as s:
            canonical = s.query(Ontology).filter_by(name="Canonical Ontology").first()
            if canonical is None:
                raise RuntimeError(
                    "Canonical Ontology not found — ensure the schema migration has run"
                )
            ont_uuid = canonical.id

            stmt = (
                insert(OntologySystem)
                .values(ontology_id=ont_uuid, name=ontology_id, version=version_tag)
                .on_conflict_do_update(
                    index_elements=["name", "version"],
                    set_={"name": ontology_id},
                )
                .returning(OntologySystem.id)
            )
            system_id = s.execute(stmt).fetchone().id

            inserted = 0
            panels = []  # (term_id, term_dict) — panel_member resolved in a 2nd pass (below)
            for t in terms:
                code = t.get("ontology_term_code") or t.get("code", "")
                display_name = t.get("name") or t.get("display_name") or code
                dt_name = t.get("data_type") or "CONCEPT"
                data_type_id = self._resolve_data_type_id(s, dt_name)

                attributes = dict(t.get("attributes") or {})
                if t.get("unit"):
                    attributes["unit"] = t["unit"]
                if t.get("description"):
                    attributes.setdefault("description", t["description"])
                # Persist the declared value-serialisation contract + io role so the
                # frontend can build model inputs generically from the term itself.
                if t.get("format") is not None:
                    attributes["format"] = t["format"]
                if t.get("required") is not None:
                    attributes["required"] = t["required"]
                if t.get("type"):
                    attributes["io_type"] = t["type"]

                tc = (t.get("term_class") or "OBSERVABLE").upper()

                stmt = (
                    insert(Term)
                    .values(
                        system_id=system_id,
                        code=code,
                        display_name=display_name,
                        attributes=attributes if attributes else None,
                        term_class=tc,
                    )
                    .on_conflict_do_nothing(index_elements=["system_id", "code"])
                )
                inserted += s.execute(stmt).rowcount

                # Operational layer (§1): place the term in exactly one definition table
                # (or none if conceptual). Panels are collected for the 2nd pass below.
                tid = s.query(Term.id).filter_by(system_id=system_id, code=code).scalar()
                if tid is not None:
                    self._store_operational_kind(s, tid, t, data_type_id, code, panels)

            # 2nd pass — panels, now that this batch's value terms exist. Members resolve by
            # code against ANY system's value_term (e.g. LOINC analytes uploaded earlier).
            for panel_id, t in panels:
                s.execute(
                    insert(PanelTerm).values(term_id=panel_id)
                    .on_conflict_do_nothing(index_elements=["term_id"])
                )
                members = (((t.get("attributes") or {}).get("completeness") or {})
                           .get("required_members") or [])
                for m in members:
                    mcode = m.get("code")
                    if not mcode:
                        continue
                    mrow = (
                        s.query(ValueTerm.term_id)
                        .join(Term, Term.id == ValueTerm.term_id)
                        .filter(Term.code == mcode)
                        .first()
                    )
                    if mrow is None:
                        continue
                    s.execute(
                        insert(PanelMember)
                        .values(panel_term_id=panel_id, member_term_id=mrow[0],
                                min_points=int(m.get("min_points") or 1))
                        .on_conflict_do_nothing(index_elements=["panel_term_id", "member_term_id"])
                    )

            # Relations are resolved in the same transaction so just-upserted terms
            # are visible. Unresolved endpoints are reported, never fatal.
            relations_inserted = 0
            relations_skipped = []
            for r in (relations or []):
                src_code = r.get("source_code")
                tgt_code = r.get("target_code")
                rel_type = r.get("type")
                if not (src_code and tgt_code and rel_type):
                    relations_skipped.append({**r, "reason": "missing source_code/target_code/type"})
                    continue
                src_id = self._resolve_term_id(s, src_code, r.get("source_system"), system_id)
                tgt_id = self._resolve_term_id(s, tgt_code, r.get("target_system"), system_id)
                if src_id is None or tgt_id is None:
                    missing = []
                    if src_id is None:
                        missing.append(f"source {src_code}")
                    if tgt_id is None:
                        missing.append(f"target {tgt_code}")
                    relations_skipped.append({
                        "source_code": src_code, "target_code": tgt_code,
                        "type": rel_type, "reason": "unresolved " + ", ".join(missing),
                    })
                    continue
                rel_stmt = (
                    insert(Relation)
                    .values(source_term_id=src_id, target_term_id=tgt_id,
                            relationship_type=rel_type)
                    .on_conflict_do_nothing(
                        index_elements=["source_term_id", "target_term_id", "relationship_type"]
                    )
                )
                relations_inserted += s.execute(rel_stmt).rowcount

            s.commit()
        return {
            "ontology_id": str(ont_uuid),
            "version_id": str(system_id),
            "terms_inserted": inserted,
            "relations_inserted": relations_inserted,
            "relations_skipped": relations_skipped,
        }

    def get_graph(self) -> dict:
        """Return the entire term network: every term as a node (with its system
        for colouring) and every relation as an edge."""
        with self._session() as s:
            term_rows = (
                s.query(Term, OntologySystem, DataType)
                .join(OntologySystem, OntologySystem.id == Term.system_id)
                # data_type lives on value_term (§1 / C2); LEFT JOIN so conceptual terms
                # (no value_term) still appear as nodes, with data_type = None.
                .outerjoin(ValueTerm, ValueTerm.term_id == Term.id)
                .outerjoin(DataType, DataType.id == ValueTerm.data_type_id)
                .order_by(OntologySystem.name, Term.code)
                .all()
            )
            # Operational kind per term (§1): VALUE|PANEL|UNIT|STRUCTURAL, or None = conceptual.
            # Read from the four definition tables directly (portable across Postgres + the
            # SQLite test engine) rather than the vw_operational_terms view.
            op_map = {}
            for cls, kind in ((ValueTerm, "VALUE"), (PanelTerm, "PANEL"),
                              (UnitTerm, "UNIT"), (StructuralTerm, "STRUCTURAL")):
                for (tid,) in s.query(cls.term_id).all():
                    op_map[str(tid)] = kind
            nodes = [
                {
                    "id": str(t.id),
                    "code": t.code,
                    "name": t.display_name,
                    "system": sysrow.name,
                    "system_id": str(sysrow.id),
                    "data_type": dt.name if dt else None,
                    "term_class": t.term_class,
                    "operational_type": op_map.get(str(t.id)),
                    # attributes carries panel completeness, units, slider specs, etc.
                    # The service-builder term picker reads attributes.completeness to
                    # render a panel's required members; HAS_MEMBER edges (below) give
                    # the member codes.
                    "attributes": t.attributes or {},
                }
                for t, sysrow, dt in term_rows
            ]
            edges = [
                {
                    "source": str(r.source_term_id),
                    "target": str(r.target_term_id),
                    "type": r.relationship_type,
                }
                for r in s.query(Relation).all()
            ]
        return {"nodes": nodes, "edges": edges}

    def list_systems(self) -> list:
        """One row per ontology system (the grouped index the browser opens on),
        with its term count. Systems with zero terms still appear."""
        with self._session() as s:
            rows = (
                s.query(
                    OntologySystem.id,
                    OntologySystem.name,
                    OntologySystem.version,
                    func.count(Term.id).label("term_count"),
                )
                .outerjoin(Term, Term.system_id == OntologySystem.id)
                .group_by(OntologySystem.id, OntologySystem.name, OntologySystem.version)
                .order_by(OntologySystem.name, OntologySystem.created_at.desc())
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "name": r.name,
                    "version": r.version,
                    "term_count": r.term_count,
                }
                for r in rows
            ]

    def list_terms_for_system(self, system_id: str, search: Optional[str] = None,
                              limit: int = 50, offset: int = 0) -> dict:
        """Paginated, optionally searched terms for one system. Returns the same
        term shape as list_terms() plus the total count for pagination."""
        with self._session() as s:
            base = (
                s.query(Term, DataType)
                .outerjoin(ValueTerm, ValueTerm.term_id == Term.id)
                .outerjoin(DataType, DataType.id == ValueTerm.data_type_id)
                .filter(Term.system_id == uuid.UUID(system_id))
            )
            if search and search.strip():
                like = f"%{search.strip()}%"
                base = base.filter(or_(Term.code.ilike(like), Term.display_name.ilike(like)))
            total = base.count()
            rows = base.order_by(Term.code).limit(limit).offset(offset).all()
            terms = [
                {
                    "id": str(t.id),
                    "ontology_version_id": str(t.system_id),
                    "code": t.code,
                    "data_type": dt.name if dt else None,
                    "display_name": t.display_name,
                    "attributes": t.attributes,
                    "term_class": t.term_class,
                }
                for t, dt in rows
            ]
        return {"total": total, "terms": terms, "limit": limit, "offset": offset}

    def get_term_relations(self, term_id: str) -> dict:
        """Relations touching one term, with the other endpoint's code/name/system
        resolved. direction 'out' = this term is the source, 'in' = the target."""
        tid = uuid.UUID(term_id)
        with self._session() as s:
            def query(this_side, other_side):
                return (
                    s.query(Relation, Term, OntologySystem)
                    .join(Term, Term.id == other_side)
                    .join(OntologySystem, OntologySystem.id == Term.system_id)
                    .filter(this_side == tid)
                    .order_by(Relation.relationship_type, Term.code)
                    .all()
                )

            def fmt(rows, direction):
                return [
                    {
                        "direction": direction,
                        "type": rel.relationship_type,
                        "term_id": str(other.id),
                        "code": other.code,
                        "name": other.display_name,
                        "system": sysrow.name,
                    }
                    for rel, other, sysrow in rows
                ]

            out_rows = query(Relation.source_term_id, Relation.target_term_id)
            in_rows = query(Relation.target_term_id, Relation.source_term_id)
            relations = fmt(out_rows, "out") + fmt(in_rows, "in")
        return {"relations": relations}

    def get_version_by_tag(self, version_tag: str) -> Optional[dict]:
        with self._session() as s:
            row = (
                s.query(OntologySystem, Ontology)
                .join(Ontology, Ontology.id == OntologySystem.ontology_id)
                .filter(OntologySystem.version == version_tag)
                .first()
            )
            if row is None:
                return None
            sys, ont = row
        return {
            "id": str(sys.id),
            "version_tag": sys.version,
            "ontology_id": str(ont.id),
            "ontology_name": ont.name,
        }

    def list_terms(self, ontology_version_id: str) -> list:
        with self._session() as s:
            rows = (
                s.query(Term, DataType)
                .outerjoin(ValueTerm, ValueTerm.term_id == Term.id)
                .outerjoin(DataType, DataType.id == ValueTerm.data_type_id)
                .filter(Term.system_id == uuid.UUID(ontology_version_id))
                .order_by(Term.code)
                .all()
            )
            return [
                {
                    "id": str(t.id),
                    "ontology_version_id": str(t.system_id),
                    "code": t.code,
                    "data_type": dt.name if dt else None,
                    "display_name": t.display_name,
                    "attributes": t.attributes,
                    "term_class": t.term_class,
                }
                for t, dt in rows
            ]
