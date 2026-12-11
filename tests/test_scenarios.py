"""Functional scenario tests (D4): S1-S6 are the five+ use-case scenarios.

Seed data used (src/db/database.py):
  ART-1042 HIGH_VALUE, open conflicts: acquisition_date, donor
  ART-2085 STANDARD,   open conflict : origin
  ART-3110 STANDARD,   one SUCCESS correction already in history
"""
from types import SimpleNamespace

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
    assert res["artifact"]["title"] == "Gilded Bronze Bodhisattva"
    fields = {c["field_name"] for c in res["open_conflicts"]}
    assert fields == {"acquisition_date", "donor"}
    dates = next(c for c in res["open_conflicts"] if c["field_name"] == "acquisition_date")
    assert (dates["catalogue_value"], dates["archival_value"]) == ("1928-04-12", "1924-09-18")


def test_s1_lookup_is_case_and_whitespace_tolerant(db_path):
    assert mt.lookup_artifact("  art-2085 ", db_path=db_path)["artifact_id"] == "ART-2085"


# S2 -- Reconcile a STANDARD artifact: applied, conflict resolved, history dated
def test_s2_reconcile_standard_artifact_succeeds(db_path):
    res = mt.reconcile_provenance(
        "ART-2085", "origin", "Fujian Export Kilns",
        "1989 Curatorial Note #12 confirms Fujian export kilns.", "Dr. A. Kapoor",
        db_path=db_path,
    )
    assert res["status"] == ActionStatus.SUCCESS.value
    assert res["applied"] is True and res["resolved_conflicts"] == 1

    after = mt.lookup_artifact("ART-2085", db_path=db_path)
    assert after["artifact"]["origin"] == "Fujian Export Kilns"
    assert after["open_conflicts"] == []

    entry = mt.get_correction_history("ART-2085", db_path=db_path)["history"][-1]
    assert entry["old_value"] == "Jiangxi, China"
    assert entry["new_value"] == "Fujian Export Kilns"
    assert entry["action_status"] == "SUCCESS"
    assert entry["created_at"]  # dated


# S3 -- HIGH_VALUE artifact: change is queued, NOT applied
def test_s3_high_value_change_is_pending_not_applied(db_path):
    res = mt.reconcile_provenance(
        "ART-1042", "acquisition_date", "1924-09-18",
        "Registrar Ledger Vol. II, p. 44 gives 1924.", db_path=db_path,
    )
    assert res["status"] == ActionStatus.PENDING_APPROVAL.value
    assert res["applied"] is False

    after = mt.lookup_artifact("ART-1042", db_path=db_path)
    assert after["artifact"]["acquisition_date"] == "1928-04-12"  # unchanged
    assert len(after["open_conflicts"]) == 2                       # still open

    hist = mt.get_correction_history("ART-1042", db_path=db_path)["history"]
    assert hist[-1]["action_status"] == "PENDING_APPROVAL"


# S4 -- Log a conservation intake
def test_s4_conservation_intake_logged(db_path):
    res = mt.log_conservation_intake(
        "ART-3110", "Flaking pigment along lower border", "high", "Intake Desk",
        db_path=db_path,
    )
    assert res["status"] == ActionStatus.SUCCESS.value
    assert res["priority"] == "HIGH"
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM conservation_intakes WHERE intake_id = ?", (res["intake_id"],)
        ).fetchone()
    assert row["artifact_id"] == "ART-3110" and row["status"] == "LOGGED"


# S5 -- Retrieve audit history (seeded correction is visible, oldest first)
def test_s5_correction_history_audit_trail(db_path):
    mt.reconcile_provenance(
        "ART-3110", "location", "Gallery 2 - Manuscripts",
        "Moved after conservation treatment, ref Move Log #7.", db_path=db_path,
    )
    res = mt.get_correction_history("ART-3110", db_path=db_path)
    assert res["status"] == ActionStatus.SUCCESS.value and res["count"] == 2
    assert [h["field_name"] for h in res["history"]] == ["period", "location"]


# S6 -- Lab notification is explicitly SIMULATED
def test_s6_lab_notification_is_simulated(db_path):
    res = mt.notify_conservation_lab("ART-3110", "Urgent review", "Please inspect the binding.")
    assert res["status"] == ActionStatus.SIMULATED.value
    assert res["sent"] is False
    assert "NOT sent" in res["message"]


# S7 -- Multi-turn: artifact supplied in turn 1 is reused in turn 2 without repeating it
def test_s7_multi_turn_context_is_reused(db_path):
    memory = DialogueMemory(db_path=db_path)
    sid = "session-multi"

    memory.save_turn(sid, "user", "Show me ART-2085")
    memory.save_turn(sid, "assistant", "Here is ART-2085 ...")
    # Turn 2 never mentions an ID ("log an intake for it")
    turn2 = "Log a crack in the neck for it, HIGH priority"
    assert memory.extract_artifact_id(turn2) is None
    active = memory.get_active_artifact_id(sid)
    assert active == "ART-2085"

    res = mt.log_conservation_intake(active, "Crack in the neck", "HIGH", db_path=db_path)
    assert res["status"] == ActionStatus.SUCCESS.value
    assert res["artifact_id"] == "ART-2085"


# S8 -- End-to-end through the Gemini engine with a scripted fake client (no API key)
class _FakeResponse:
    def __init__(self, text=None, calls=None):
        from google.genai import types

        self.text = text
        self.function_calls = calls or []
        parts = [types.Part.from_text(text=text or "")]
        self.candidates = [SimpleNamespace(content=types.Content(role="model", parts=parts))]


class _ScriptedClient:
    """Plays back: turn-1 lookup call -> text; turn-2 intake call -> text."""

    def __init__(self):
        self.contexts_seen = []
        self._script = [
            _FakeResponse(calls=[SimpleNamespace(name="_lookup_artifact", args={"artifact_id": "ART-2085"})]),
            _FakeResponse(text="ART-2085 has 1 open conflict (origin)."),
            None,  # filled lazily below
            _FakeResponse(text="Intake logged (SUCCESS)."),
        ]
        self.models = SimpleNamespace(generate_content=self._generate)
        self._i = 0

    def _generate(self, model, contents, config):
        self.contexts_seen.append(contents[-1].parts[0].text)
        if self._i == 2:  # turn 2: model must use the remembered artifact id
            ctx = contents[-1].parts[0].text
            assert "[Active Artifact Context: ART-2085]" in ctx
            self._script[2] = _FakeResponse(calls=[SimpleNamespace(
                name="_log_conservation_intake",
                args={"artifact_id": "ART-2085", "condition_issue": "Hairline crack", "priority": "HIGH"},
            )])
        resp = self._script[self._i]
        self._i += 1
        return resp


def test_s8_engine_multi_turn_with_fake_llm(db_path):
    pytest.importorskip("google.genai")
    from src.llm.gemini_engine import GeminiProvenanceEngine

    engine = GeminiProvenanceEngine(db_path=db_path, client=_ScriptedClient())
    first = engine.chat("e2e", "Check ART-2085 please")
    assert first["active_artifact_id"] == "ART-2085"
    assert first["tool_calls"][0]["result"]["status"] == "SUCCESS"

    second = engine.chat("e2e", "Log a hairline crack on it, high priority")
    assert second["tool_calls"][0]["tool"] == "_log_conservation_intake"
    assert second["action_status"] == "SUCCESS"
    with get_connection(db_path) as conn:
        n = conn.execute("SELECT COUNT(*) FROM conservation_intakes WHERE artifact_id='ART-2085'").fetchone()[0]
    assert n == 1
