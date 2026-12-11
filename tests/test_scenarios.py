"""Functional scenario tests (D4). Seed data: ART-1042 HIGH_VALUE, ART-2085 and ART-3110 STANDARD."""
import pytest

from src.db.database import get_connection, init_db
from src.dialogue.memory import DialogueMemory
from src.tools import museum_tools as mt
from src.tools.museum_tools import ActionStatus


@pytest.fixture()
def db_path(tmp_path):
    """Fresh, seeded SQLite file for every test."""
    path = str(tmp_path / "test_museum.db")
    init_db(path)
    return path


# S1 -- Inspect an artifact and surface conflicting provenance fields
def test_s1_lookup_surfaces_conflicts(db_path):
    res = mt.lookup_artifact("ART-1042", db_path=db_path)
    assert res["status"] == ActionStatus.SUCCESS.value
    assert {c["field_name"] for c in res["open_conflicts"]} == {"acquisition_date", "donor"}


# S2 -- Reconcile a STANDARD artifact: applied, conflict resolved, history recorded
def test_s2_reconcile_standard_artifact_succeeds(db_path):
    res = mt.reconcile_provenance(
        "ART-2085", "origin", "Fujian Export Kilns",
        "1989 Curatorial Note #12 confirms Fujian export kilns.", db_path=db_path,
    )
    assert res["status"] == ActionStatus.SUCCESS.value and res["applied"] is True

    after = mt.lookup_artifact("ART-2085", db_path=db_path)
    assert after["artifact"]["origin"] == "Fujian Export Kilns"
    assert after["open_conflicts"] == []
    assert mt.get_correction_history("ART-2085", db_path=db_path)["history"][-1]["old_value"] == "Jiangxi, China"


# S3 -- HIGH_VALUE artifact: change is queued, NOT applied
def test_s3_high_value_change_is_pending_not_applied(db_path):
    res = mt.reconcile_provenance(
        "ART-1042", "acquisition_date", "1924-09-18",
        "Registrar Ledger Vol. II, p. 44 gives 1924.", db_path=db_path,
    )
    assert res["status"] == ActionStatus.PENDING_APPROVAL.value and res["applied"] is False

    after = mt.lookup_artifact("ART-1042", db_path=db_path)
    assert after["artifact"]["acquisition_date"] == "1928-04-12"  # unchanged
    assert len(after["open_conflicts"]) == 2                       # still open


# S4 -- Log a conservation intake
def test_s4_conservation_intake_logged(db_path):
    res = mt.log_conservation_intake("ART-3110", "Flaking pigment", "high", db_path=db_path)
    assert res["status"] == ActionStatus.SUCCESS.value and res["priority"] == "HIGH"
    with get_connection(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM conservation_intakes").fetchone()[0] == 1


# S5 -- Correction history is dated and ordered
def test_s5_correction_history_audit_trail(db_path):
    mt.reconcile_provenance(
        "ART-3110", "location", "Gallery 2 - Manuscripts",
        "Moved after treatment, ref Move Log #7.", db_path=db_path,
    )
    res = mt.get_correction_history("ART-3110", db_path=db_path)
    assert res["count"] == 2
    assert [h["field_name"] for h in res["history"]] == ["period", "location"]


# S6 -- Lab notification is explicitly SIMULATED
def test_s6_lab_notification_is_simulated():
    res = mt.notify_conservation_lab("ART-3110", "Urgent review", "Please inspect the binding.")
    assert res["status"] == ActionStatus.SIMULATED.value and res["sent"] is False


# S7 -- Multi-turn: artifact from turn 1 is reused in turn 2 without repeating it
def test_s7_multi_turn_context_is_reused(db_path):
    memory = DialogueMemory(db_path=db_path)
    memory.save_turn("sess", "user", "Show me ART-2085")
    follow_up = "Log a crack in the neck for it, HIGH priority"
    assert memory.extract_artifact_id(follow_up) is None  # user did not repeat the ID

    active = memory.get_active_artifact_id("sess")
    assert active == "ART-2085"
    res = mt.log_conservation_intake(active, "Crack in the neck", "HIGH", db_path=db_path)
    assert res["status"] == ActionStatus.SUCCESS.value and res["artifact_id"] == "ART-2085"
