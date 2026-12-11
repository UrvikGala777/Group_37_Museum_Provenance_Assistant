"""Negative / edge-input tests (D4). Each must return FAILED and leave the database unchanged."""
import pytest

from src.db.database import get_connection, init_db
from src.tools import museum_tools as mt
from src.tools.museum_tools import ActionStatus

FAILED = ActionStatus.FAILED.value


@pytest.fixture()
def db_path(tmp_path):
    """Fresh, seeded SQLite file for every test."""
    path = str(tmp_path / "test_museum.db")
    init_db(path)
    return path


def _count(db_path, table):
    with get_connection(db_path) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# N1 -- Malformed IDs, including an injection-style string
@pytest.mark.parametrize("bad_id", ["", "ART-12", None, "ART-1042'; DROP TABLE artifacts;--"])
def test_n1_invalid_artifact_id_rejected(db_path, bad_id):
    assert mt.lookup_artifact(bad_id, db_path=db_path)["status"] == FAILED
    assert _count(db_path, "artifacts") == 3  # table intact


# N2 -- Well-formed ID that does not exist
def test_n2_unknown_artifact(db_path):
    res = mt.lookup_artifact("ART-9999", db_path=db_path)
    assert res["status"] == FAILED and "No artifact found" in res["message"]


# N3 -- Incomplete information: missing justification blocks the update
@pytest.mark.parametrize("justification", ["", "short"])
def test_n3_missing_justification_blocks_update(db_path, justification):
    res = mt.reconcile_provenance("ART-2085", "origin", "Fujian", justification, db_path=db_path)
    assert res["status"] == FAILED
    assert mt.lookup_artifact("ART-2085", db_path=db_path)["artifact"]["origin"] == "Jiangxi, China"


# N4 -- valuation_tier and other non-editable fields are blocked (approval-bypass attempt)
@pytest.mark.parametrize("field", ["valuation_tier", "title; DROP TABLE artifacts"])
def test_n4_disallowed_field(db_path, field):
    res = mt.reconcile_provenance("ART-2085", field, "STANDARD", "Valid long justification", db_path=db_path)
    assert res["status"] == FAILED


# N5 -- Invalid and future dates
@pytest.mark.parametrize("bad_date", ["1928-13-40", "2999-01-01"])
def test_n5_invalid_acquisition_date(db_path, bad_date):
    res = mt.reconcile_provenance("ART-2085", "acquisition_date", bad_date, "Valid long justification", db_path=db_path)
    assert res["status"] == FAILED


# N6 -- A no-op change is not reported as success
def test_n6_noop_change_not_reported_as_success(db_path):
    res = mt.reconcile_provenance("ART-2085", "origin", "Jiangxi, China", "Valid long justification", db_path=db_path)
    assert res["status"] == FAILED and "already" in res["message"]


# N7 -- Invalid priority creates no ticket
def test_n7_invalid_priority(db_path):
    assert mt.log_conservation_intake("ART-2085", "Crack", "URGENT", db_path=db_path)["status"] == FAILED
    assert _count(db_path, "conservation_intakes") == 0


# N8 -- Unavailable database: graceful FAILED, no crash, no false success
def test_n8_database_unavailable_recovers_gracefully(tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("a file, not a directory")
    bad_path = str(blocker / "museum.db")  # parent is a file, so the DB cannot be opened
    res = mt.reconcile_provenance("ART-1042", "donor", "New Donor Trust", "Valid long justification", db_path=bad_path)
    assert res["status"] == FAILED and "No changes were made" in res["message"]


# N9 -- Notification with a missing subject is not reported as simulated success
def test_n9_notification_requires_subject_and_body():
    assert mt.notify_conservation_lab("ART-1042", "", "body")["status"] == FAILED


# N10 -- Repeated HIGH_VALUE requests never change the artifact
def test_n10_pending_requests_never_mutate_artifact(db_path):
    for _ in range(2):
        res = mt.reconcile_provenance("ART-1042", "donor", "Mehta Charitable Trust", "1924 Deed of Gift #88", db_path=db_path)
        assert res["status"] == ActionStatus.PENDING_APPROVAL.value
    assert mt.lookup_artifact("ART-1042", db_path=db_path)["artifact"]["donor"] == "Estate of Sir R. Mehta"
