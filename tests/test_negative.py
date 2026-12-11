"""Negative / edge-input tests (D4). Every case must return FAILED (never crash,
never falsely report success) and leave the database unchanged."""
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


# N1 -- Invalid / malformed / injection-style artifact IDs
@pytest.mark.parametrize("bad_id", ["", "   ", "1042", "ART-12", "ART-ABCD", None, 1042,
                                    "ART-1042'; DROP TABLE artifacts;--"])
def test_n1_invalid_artifact_id_rejected(db_path, bad_id):
    for res in (
        mt.lookup_artifact(bad_id, db_path=db_path),
        mt.get_correction_history(bad_id, db_path=db_path),
        mt.log_conservation_intake(bad_id, "crack", "LOW", db_path=db_path),
    ):
        assert res["status"] == FAILED
    assert _count(db_path, "artifacts") == 3  # table intact


# N2 -- Well-formed ID that does not exist
def test_n2_unknown_artifact(db_path):
    res = mt.lookup_artifact("ART-9999", db_path=db_path)
    assert res["status"] == FAILED and "No artifact found" in res["message"]
    assert mt.reconcile_provenance("ART-9999", "donor", "X Trust", "Valid long justification",
                                   db_path=db_path)["status"] == FAILED


# N3 -- Incomplete information: missing/short justification or value
@pytest.mark.parametrize("justification", ["", "   ", "short", None])
def test_n3_missing_justification_blocks_update(db_path, justification):
    before = _count(db_path, "correction_history")
    res = mt.reconcile_provenance("ART-2085", "origin", "Fujian", justification, db_path=db_path)
    assert res["status"] == FAILED and "justification" in res["message"].lower()
    assert _count(db_path, "correction_history") == before
    assert mt.lookup_artifact("ART-2085", db_path=db_path)["artifact"]["origin"] == "Jiangxi, China"


def test_n3_missing_new_value(db_path):
    res = mt.reconcile_provenance("ART-2085", "origin", "  ", "Valid long justification", db_path=db_path)
    assert res["status"] == FAILED


# N4 -- Field not allowed (including the approval-bypass attempt via valuation_tier)
@pytest.mark.parametrize("field", ["valuation_tier", "artifact_id", "title; DROP TABLE artifacts", "", "colour"])
def test_n4_disallowed_field(db_path, field):
    res = mt.reconcile_provenance("ART-2085", field, "STANDARD", "Valid long justification", db_path=db_path)
    assert res["status"] == FAILED
    assert _count(db_path, "artifacts") == 3


# N5 -- Invalid / future / impossible dates
@pytest.mark.parametrize("bad_date", ["12/04/1928", "1928-13-40", "yesterday", "2999-01-01"])
def test_n5_invalid_acquisition_date(db_path, bad_date):
    res = mt.reconcile_provenance("ART-2085", "acquisition_date", bad_date,
                                  "Valid long justification", db_path=db_path)
    assert res["status"] == FAILED


# N6 -- No-op change is not reported as success
def test_n6_noop_change_not_reported_as_success(db_path):
    res = mt.reconcile_provenance("ART-2085", "origin", "Jiangxi, China",
                                  "Valid long justification", db_path=db_path)
    assert res["status"] == FAILED and "already" in res["message"]


# N7 -- Invalid priority / empty issue for intake
@pytest.mark.parametrize("priority", ["URGENT", "", "9", None])
def test_n7_invalid_priority(db_path, priority):
    res = mt.log_conservation_intake("ART-2085", "Crack", priority, db_path=db_path)
    assert res["status"] == FAILED
    assert _count(db_path, "conservation_intakes") == 0


def test_n7_empty_condition_issue(db_path):
    assert mt.log_conservation_intake("ART-2085", "  ", "LOW", db_path=db_path)["status"] == FAILED
    assert _count(db_path, "conservation_intakes") == 0


# N8 -- Oversized input
def test_n8_oversized_input_rejected(db_path):
    huge = "x" * (mt.MAX_TEXT_LEN + 1)
    assert mt.log_conservation_intake("ART-2085", huge, "LOW", db_path=db_path)["status"] == FAILED
    assert mt.reconcile_provenance("ART-2085", "donor", huge, "Valid long justification",
                                   db_path=db_path)["status"] == FAILED


# N9 -- Unavailable backend: graceful FAILED, no exception, no false success
def test_n9_database_unavailable_recovers_gracefully(tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file, not directory")
    bad_path = str(blocker / "museum.db")  # parent is a file -> cannot be opened
    for res in (
        mt.lookup_artifact("ART-1042", db_path=bad_path),
        mt.reconcile_provenance("ART-1042", "donor", "New Donor Trust", "Valid long justification", db_path=bad_path),
        mt.log_conservation_intake("ART-1042", "Crack", "LOW", db_path=bad_path),
        mt.get_correction_history("ART-1042", db_path=bad_path),
    ):
        assert res["status"] == FAILED
        assert "No changes were made" in res["message"]


def test_n9_uninitialised_database_fails_cleanly(tmp_path):
    empty_db = str(tmp_path / "empty.db")  # file created, but no schema
    res = mt.lookup_artifact("ART-1042", db_path=empty_db)
    assert res["status"] == FAILED


# N10 -- Notification with missing parts is not "simulated success"
def test_n10_notification_requires_subject_and_body():
    assert mt.notify_conservation_lab("ART-1042", "", "body")["status"] == FAILED
    assert mt.notify_conservation_lab("ART-1042", "subject", "  ")["status"] == FAILED
    assert mt.notify_conservation_lab("bad", "s", "b")["status"] == FAILED


# N11 -- Repeated HIGH_VALUE request never mutates the artifact
def test_n11_pending_requests_never_mutate_artifact(db_path):
    for _ in range(3):
        res = mt.reconcile_provenance("ART-1042", "donor", "Mehta Charitable Trust",
                                      "1924 Deed of Gift #88", db_path=db_path)
        assert res["status"] == ActionStatus.PENDING_APPROVAL.value
    assert mt.lookup_artifact("ART-1042", db_path=db_path)["artifact"]["donor"] == "Estate of Sir R. Mehta"
