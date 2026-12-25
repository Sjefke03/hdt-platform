"""
Tests for the sbml executable format at the manifest and storage layers:
shared/schemas.py (ExecutableManifest / ExecutableSpec / SbmlSpec) and
executable_manager/repository.py (artifact storage and the answer shape).

Uses the SQLite in-memory DB via the db_session_factory fixture from conftest.
"""
import base64
import hashlib
import uuid

import pytest
from pydantic import ValidationError

from shared.orm_models import ExecutableVersion
from shared.schemas import ExecutableManifest, ExecutableSpec, SbmlSpec
from tests.sbml_fixtures import MINI_SBML_DOCUMENT, mini_sbml_spec


def _checksum(document: str) -> str:
    return "sha256:" + hashlib.sha256(document.encode("utf-8")).hexdigest()


def _sbml_manifest(**spec_overrides) -> dict:
    return {
        "executable_id": "mini-decay",
        "name": "Minimal decay",
        "version": "1.0.0",
        "description": "Test sbml executable",
        "ontology_version_tag": "HDT-SBML-1.0.0",
        "executable": {"format": "sbml", "sbml": mini_sbml_spec(**spec_overrides)},
        "definitions": [],
    }


def _docker_manifest() -> dict:
    return {
        "executable_id": "edes-cgm",
        "name": "EDES CGM estimator",
        "version": "1.0.0",
        "description": "Test docker executable",
        "ontology_version_tag": "HDT-EDES-1.0.0",
        "executable": {"image_uri": "executable_registry:5000/edes-cgm:1.0.0",
                       "execution_command": [], "env_vars": None},
        "definitions": [],
    }


# ── Manifest validation ───────────────────────────────────────────────────────

def test_format_defaults_to_docker():
    """Every pre-format manifest stays valid, unchanged."""
    m = ExecutableManifest(**_docker_manifest())
    assert m.executable.format == "docker"
    assert m.executable.sbml is None
    assert m.image_uri == "executable_registry:5000/edes-cgm:1.0.0"


def test_legacy_flat_manifest_still_normalises():
    legacy = {
        "executable_id": "edes-cgm", "name": "n", "version": "1.0.0", "description": "d",
        "ontology_version_tag": "t", "image_uri": "img:1.0",
        "execution_command": ["julia", "run.jl"], "env_vars": {"K": "V"},
        "definitions": [],
    }
    m = ExecutableManifest(**legacy)
    assert m.executable.format == "docker"
    assert m.executable.image_uri == "img:1.0"
    assert m.executable.execution_command == ["julia", "run.jl"]
    assert m.executable.env_vars == {"K": "V"}


def test_sbml_manifest_validates():
    m = ExecutableManifest(**_sbml_manifest())
    assert m.executable.format == "sbml"
    assert m.executable.image_uri is None
    assert m.executable.sbml.simulation.end == 10
    assert m.executable.sbml.outputs[0].selection == "[A]"
    # the sbml format never populates the legacy flat docker fields
    assert m.image_uri is None


def test_docker_format_requires_an_image():
    with pytest.raises(ValidationError, match="image_uri is required"):
        ExecutableSpec(format="docker", execution_command=[])


def test_docker_format_rejects_an_sbml_spec():
    with pytest.raises(ValidationError, match="sbml must be absent"):
        ExecutableSpec(format="docker", image_uri="img:1.0", sbml=mini_sbml_spec())


def test_sbml_format_requires_an_sbml_spec():
    with pytest.raises(ValidationError, match="sbml is required"):
        ExecutableSpec(format="sbml")


def test_sbml_format_rejects_an_image():
    with pytest.raises(ValidationError, match="image_uri must be absent"):
        ExecutableSpec(format="sbml", image_uri="img:1.0", sbml=mini_sbml_spec())


def test_sbml_manifest_rejects_legacy_flat_docker_fields():
    bad = _sbml_manifest()
    bad["image_uri"] = "img:1.0"
    with pytest.raises(ValidationError, match="legacy top-level docker fields"):
        ExecutableManifest(**bad)


def test_unknown_format_is_rejected():
    with pytest.raises(ValidationError, match="unknown executable format"):
        ExecutableSpec(format="wasm", image_uri="img:1.0")


def test_sbml_spec_requires_exactly_one_document_source():
    with pytest.raises(ValidationError, match="exactly one of document"):
        SbmlSpec(outputs=[{"name": "a", "selection": "[A]"}])
    with pytest.raises(ValidationError, match="exactly one of document"):
        SbmlSpec(document=MINI_SBML_DOCUMENT, document_path="models/mini.xml",
                 outputs=[{"name": "a", "selection": "[A]"}])
    assert SbmlSpec(document_path="models/mini.xml",
                    outputs=[{"name": "a", "selection": "[A]"}]).document_path


def test_sbml_spec_requires_an_output():
    with pytest.raises(ValidationError, match="at least one output"):
        SbmlSpec(document=MINI_SBML_DOCUMENT)


def test_sbml_output_needs_exactly_one_of_selection_or_expr():
    with pytest.raises(ValidationError, match="exactly one of"):
        SbmlSpec(document=MINI_SBML_DOCUMENT, outputs=[{"name": "a"}])
    with pytest.raises(ValidationError, match="exactly one of"):
        SbmlSpec(document=MINI_SBML_DOCUMENT,
                 outputs=[{"name": "a", "selection": "[A]", "expr": "final('[A]')"}])
    with pytest.raises(ValidationError, match="always a scalar"):
        SbmlSpec(document=MINI_SBML_DOCUMENT,
                 outputs=[{"name": "a", "expr": "final('[A]')", "kind": "series"}])


def test_sbml_parameter_needs_a_source():
    with pytest.raises(ValidationError, match="needs one of"):
        SbmlSpec(document=MINI_SBML_DOCUMENT, parameters=[{"target": "k"}],
                 outputs=[{"name": "a", "selection": "[A]"}])
    with pytest.raises(ValidationError, match="not both"):
        SbmlSpec(document=MINI_SBML_DOCUMENT,
                 parameters=[{"target": "k", "input": "k_in", "const": 1.0}],
                 outputs=[{"name": "a", "selection": "[A]"}])


def test_sbml_parameter_apply_defaults_to_direct_and_admits_initial():
    spec = SbmlSpec(
        document=MINI_SBML_DOCUMENT,
        parameters=[{"target": "k", "const": 0.1},
                    {"target": "BW", "input": "body_weight", "default": 70,
                     "apply": "initial"}],
        outputs=[{"name": "a", "selection": "[A]"}],
    )
    assert spec.parameters[0].apply == "direct"
    assert spec.parameters[1].apply == "initial"


def test_sbml_parameter_rejects_an_unknown_apply():
    with pytest.raises(ValidationError, match="apply must be 'direct' or 'initial'"):
        SbmlSpec(document=MINI_SBML_DOCUMENT,
                 parameters=[{"target": "BW", "const": 70, "apply": "reset"}],
                 outputs=[{"name": "a", "selection": "[A]"}])


# ── Repository: storage round-trip ────────────────────────────────────────────

def test_upsert_sbml_executable_stores_document_and_checksum(executable_repo, db_session_factory):
    version_id = executable_repo.upsert_executable(_sbml_manifest())

    with db_session_factory() as s:
        row = s.query(ExecutableVersion).filter_by(id=uuid.UUID(version_id)).first()
    assert row.format == "sbml"
    assert row.image_uri is None
    assert row.artifact_document == MINI_SBML_DOCUMENT
    assert row.artifact_checksum == _checksum(MINI_SBML_DOCUMENT)
    # the document is split off from the rest of the spec, which is stored as-is
    assert "document" not in row.artifact
    assert row.artifact["simulation"]["end"] == 10
    assert row.artifact["provenance"]["license"] == "CC0-1.0"


def test_get_sbml_executable_inlines_the_document(executable_repo):
    executable_repo.upsert_executable(_sbml_manifest())
    info = executable_repo.get_executable("mini-decay")

    assert info["executable"]["format"] == "sbml"
    assert info["executable"]["image_uri"] is None
    assert info["executable"]["sbml"]["document"] == MINI_SBML_DOCUMENT
    assert info["executable"]["sbml"]["checksum"] == _checksum(MINI_SBML_DOCUMENT)
    assert info["executable"]["sbml"]["outputs"][0]["name"] == "a_course"


def test_list_executables_carries_the_format(executable_repo):
    executable_repo.upsert_executable(_sbml_manifest())
    executable_repo.upsert_executable(_docker_manifest())
    by_id = {e["executable_id"]: e for e in executable_repo.list_executables()}
    assert by_id["mini-decay"]["executable"]["format"] == "sbml"
    assert by_id["edes-cgm"]["executable"]["format"] == "docker"
    assert "sbml" not in by_id["edes-cgm"]["executable"]


def test_docker_answer_is_unchanged_apart_from_format(executable_repo):
    executable_repo.upsert_executable(_docker_manifest())
    info = executable_repo.get_executable("edes-cgm")
    assert info["executable"] == {
        "image_uri": "executable_registry:5000/edes-cgm:1.0.0",
        "execution_command": [],
        "env_vars": None,
        "format": "docker",
    }
    assert info["image_uri"] == "executable_registry:5000/edes-cgm:1.0.0"
    assert info["execution_command"] == []
    assert info["env_vars"] is None


def test_upsert_accepts_a_base64_document(executable_repo):
    manifest = _sbml_manifest()
    spec = manifest["executable"]["sbml"]
    spec.pop("document")
    spec["document_base64"] = base64.b64encode(MINI_SBML_DOCUMENT.encode()).decode()
    executable_repo.upsert_executable(manifest)

    info = executable_repo.get_executable("mini-decay")
    assert info["executable"]["sbml"]["document"] == MINI_SBML_DOCUMENT
    assert info["executable"]["sbml"]["checksum"] == _checksum(MINI_SBML_DOCUMENT)


def test_upsert_verifies_a_declared_checksum(executable_repo):
    good = _sbml_manifest(checksum=_checksum(MINI_SBML_DOCUMENT))
    assert executable_repo.upsert_executable(good)

    bad = _sbml_manifest(checksum="sha256:" + "0" * 64)
    with pytest.raises(ValueError, match="checksum mismatch"):
        executable_repo.upsert_executable(bad)


def test_upsert_rejects_sbml_without_a_licence(executable_repo):
    """§8: the document is distributed with the platform, so its licence travels
    with it — no licence, no upload."""
    with pytest.raises(ValueError, match="provenance.license"):
        executable_repo.upsert_executable(_sbml_manifest(provenance={"attribution": "someone"}))
    with pytest.raises(ValueError, match="provenance.license"):
        executable_repo.upsert_executable(_sbml_manifest(provenance=None))


def test_upsert_rejects_an_unresolved_document_path(executable_repo):
    manifest = _sbml_manifest()
    spec = manifest["executable"]["sbml"]
    spec.pop("document")
    spec["document_path"] = "models/mini.xml"
    with pytest.raises(ValueError, match="document_path must be resolved"):
        executable_repo.upsert_executable(manifest)


def test_upsert_rejects_an_empty_document(executable_repo):
    with pytest.raises(ValueError, match="empty"):
        executable_repo.upsert_executable(_sbml_manifest(document="   "))


def test_upsert_rejects_an_unknown_format(executable_repo):
    manifest = _sbml_manifest()
    manifest["executable"]["format"] = "wasm"
    with pytest.raises(ValueError, match="unknown executable format"):
        executable_repo.upsert_executable(manifest)


def test_re_upsert_changes_the_document_and_its_checksum(executable_repo):
    executable_repo.upsert_executable(_sbml_manifest())
    changed = MINI_SBML_DOCUMENT.replace('value="0.1"', 'value="0.2"')
    executable_repo.upsert_executable(_sbml_manifest(document=changed))

    info = executable_repo.get_executable("mini-decay")
    assert info["executable"]["sbml"]["document"] == changed
    assert info["executable"]["sbml"]["checksum"] == _checksum(changed)


def test_registry_check_skips_sbml_executables(executable_repo, mocker):
    """An sbml executable has no image in the registry; the cross-reference must
    skip it rather than trip over a null image_uri."""
    from executable_manager import logic
    mocker.patch.object(logic, "_requests", autospec=True)
    logic._requests.get.return_value.status_code = 200
    logic._requests.get.return_value.json.return_value = {"repositories": [], "tags": []}

    executable_repo.upsert_executable(_sbml_manifest())
    status = logic.registry_status("http://registry", executable_repo.list_executables())
    assert status["executables_with_status"] == []
