import uuid
import pytest
from sqlalchemy import create_engine, JSON
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql.schema import ColumnDefault
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from unittest.mock import MagicMock

from shared.orm_models import (
    Base, DataType, Ontology, OntologySystem, Service, AppUser, VisualComponent,
    ValueTerm, UnitTerm,
)

import management_data_manager.repository as _mgmt_repo_mod
import ontology_manager.repository as _ont_repo_mod
import executable_manager.repository as _executable_repo_mod
import user_data_manager.repository as _user_repo_mod
import orchestrator.repository as _orch_repo_mod

from management_data_manager.repository import ManagementRepository
from ontology_manager.repository import OntologyRepository
from executable_manager.repository import ExecutableRepository
from user_data_manager.repository import UserDataRepository


# ── One-time metadata patch (session-scoped) ──────────────────────────────────

@pytest.fixture(scope="session", autouse=True)
def _patch_metadata_once():
    """Replace PostgreSQL-specific column types with SQLite-compatible equivalents."""
    for table in Base.metadata.tables.values():
        for col in table.columns:
            if isinstance(col.type, JSONB):
                col.type = JSON()
            if isinstance(col.type, PG_UUID) and col.server_default is not None:
                col.server_default = None
                col.default = ColumnDefault(uuid.uuid4)


# ── Per-test SQLite engine + patched insert ───────────────────────────────────

@pytest.fixture
def db_session_factory(monkeypatch):
    """Fresh SQLite in-memory DB per test with PostgreSQL insert dialect patched."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    monkeypatch.setattr(_mgmt_repo_mod, "insert", sqlite_insert)
    monkeypatch.setattr(_ont_repo_mod, "insert", sqlite_insert)
    monkeypatch.setattr(_executable_repo_mod, "insert", sqlite_insert)
    monkeypatch.setattr(_user_repo_mod, "insert", sqlite_insert)
    monkeypatch.setattr(_orch_repo_mod, "insert", sqlite_insert)

    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory

    Base.metadata.drop_all(engine)
    engine.dispose()


# ── Repository fixtures ───────────────────────────────────────────────────────

@pytest.fixture
def management_repo(db_session_factory):
    return ManagementRepository(db_session_factory)


@pytest.fixture
def ontology_repo(db_session_factory):
    return OntologyRepository(db_session_factory)


@pytest.fixture
def executable_repo(db_session_factory):
    return ExecutableRepository(db_session_factory)


@pytest.fixture
def user_repo(db_session_factory):
    return UserDataRepository(db_session_factory)


# ── Seed helpers (plain functions, not fixtures) ──────────────────────────────

def seed_data_type(session, name: str, description: str = None):
    dt = DataType(id=uuid.uuid4(), name=name, description=description)
    session.add(dt)
    session.flush()
    return dt


def seed_ontology(session, name: str = "Canonical Ontology"):
    ont = Ontology(id=uuid.uuid4(), name=name)
    session.add(ont)
    session.flush()
    return ont


def seed_ontology_system(session, ontology_id, name: str, version: str):
    sys_ = OntologySystem(id=uuid.uuid4(), ontology_id=ontology_id, name=name, version=version)
    session.add(sys_)
    session.flush()
    return sys_


def seed_service(session, name: str, description: str = None):
    svc = Service(id=uuid.uuid4(), name=name, description=description)
    session.add(svc)
    session.flush()
    return svc


def seed_app_user(session, external_id: str):
    user = AppUser(id=uuid.uuid4(), external_identity_id=external_id)
    session.add(user)
    session.flush()
    return user


def seed_visual_component(session, name: str, component_key: str):
    vc = VisualComponent(id=uuid.uuid4(), name=name, component_key=component_key)
    session.add(vc)
    session.flush()
    return vc


def seed_value_term(session, term_id, data_type_id):
    """Make a term a value_term (v2 §1 / C2): data_type lives here, not on term. Call
    for any OBSERVABLE/value term whose data_type a reader or observation write needs."""
    vt = ValueTerm(term_id=term_id, data_type_id=data_type_id)
    session.add(vt)
    session.flush()
    return vt


def seed_unit_term(session, term_id, canonical_symbol: str):
    """Make a term a unit_term (v2 §1): it carries the platform's canonical unit symbol.
    An observation's unit_term_id resolves to one of these."""
    ut = UnitTerm(term_id=term_id, canonical_symbol=canonical_symbol)
    session.add(ut)
    session.flush()
    return ut


# ── Legacy fixtures (kept for existing tests) ─────────────────────────────────

@pytest.fixture
def mock_publish(mocker):
    def _patch(svc):
        mocker.patch.object(svc, "_publish")
        return svc
    return _patch


@pytest.fixture
def sync_returns(mocker):
    def _setup(return_value=None):
        rv = return_value if return_value is not None else {"status": "ok", "correlation_id": "test-id"}

        def fake_sync(producer_fn, corr_id, timeout=5.0):
            producer_fn()
            return rv

        mocker.patch("user_api.state._sync", side_effect=fake_sync)
        return rv

    return _setup
