"""Museum domain tools (Module 4).

Status semantics (assignment D4 requirement):
    SUCCESS           - the operation really happened and was committed to SQLite.
    PENDING_APPROVAL  - the request was recorded but NOT applied; needs Chief Curator.
    SIMULATED         - no real external effect occurred (e.g. lab notification).
    FAILED            - validation or backend error; nothing was changed.

"""

import functools
import re
import sqlite3
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, Optional

from src.db.database import DEFAULT_DB_PATH, get_connection


class ActionStatus(str, Enum):
    SUCCESS = "SUCCESS"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    SIMULATED = "SIMULATED"
    FAILED = "FAILED"


ARTIFACT_ID_RE = re.compile(r"^ART-\d{4}$")

EDITABLE_FIELDS = (
    "acquisition_date",
    "donor",
    "origin",
    "period",
    "creator",
    "location",
)
VALID_PRIORITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
APPROVAL_REQUIRED_TIER = "HIGH_VALUE"

MIN_JUSTIFICATION_LEN = 10
MAX_TEXT_LEN = 500


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _result(status: ActionStatus, action: str, message: str, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"status": status.value, "action": action, "message": message}
    out.update(extra)
    return out


def _failed(action: str, message: str, **extra: Any) -> Dict[str, Any]:
    return _result(ActionStatus.FAILED, action, message, **extra)


def _safe(action: str) -> Callable:
    """Convert unexpected backend errors into a FAILED result (never crash)."""

    def decorator(fn: Callable[..., Dict[str, Any]]) -> Callable[..., Dict[str, Any]]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            try:
                return fn(*args, **kwargs)
            except (sqlite3.Error, OSError) as exc:
                return _failed(
                    action,
                    f"Database unavailable or error while running {action}: {exc}. "
                    "No changes were made.",
                )

        return wrapper

    return decorator


def _normalise_artifact_id(artifact_id: Any) -> Optional[str]:
    if not isinstance(artifact_id, str):
        return None
    candidate = artifact_id.strip().upper()
    return candidate if ARTIFACT_ID_RE.match(candidate) else None


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _fetch_artifact(conn: sqlite3.Connection, artifact_id: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM artifacts WHERE artifact_id = ?", (artifact_id,)
    ).fetchone()


def _validate_field_value(field_name: str, new_value: str) -> Optional[str]:
    """Return an error message if new_value is invalid for field_name."""
    if field_name == "acquisition_date":
        try:
            parsed = datetime.strptime(new_value, "%Y-%m-%d")
        except ValueError:
            return "acquisition_date must be a real date in YYYY-MM-DD format."
        if parsed.date() > datetime.now(timezone.utc).date():
            return "acquisition_date cannot be in the future."
    return None


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #
@_safe("lookup_artifact")
def lookup_artifact(artifact_id: str, db_path: str = DEFAULT_DB_PATH) -> Dict[str, Any]:
    """Look up an artifact and its OPEN provenance conflicts (read-only)."""
    action = "lookup_artifact"
    norm_id = _normalise_artifact_id(artifact_id)
    if norm_id is None:
        return _failed(action, "Invalid artifact ID. Expected format ART-#### (e.g., ART-1042).")

    with get_connection(db_path) as conn:
        row = _fetch_artifact(conn, norm_id)
        if row is None:
            return _failed(action, f"No artifact found with ID {norm_id}.", artifact_id=norm_id)
        conflicts = conn.execute(
            """
            SELECT conflict_id, field_name, catalogue_value, archival_value, source_ref, status
            FROM provenance_conflicts
            WHERE artifact_id = ? AND status = 'OPEN'
            ORDER BY conflict_id
            """,
            (norm_id,),
        ).fetchall()

    return _result(
        ActionStatus.SUCCESS,
        action,
        f"Found {norm_id} with {len(conflicts)} open provenance conflict(s).",
        artifact_id=norm_id,
        artifact=dict(row),
        open_conflicts=[dict(c) for c in conflicts],
    )


@_safe("reconcile_provenance")
def reconcile_provenance(
    artifact_id: str,
    field_name: str,
    new_value: str,
    justification: str,
    updated_by: str = "Curator",
    db_path: str = DEFAULT_DB_PATH,
) -> Dict[str, Any]:
    """Reconcile one provenance field, always recording a dated correction-history row.

    STANDARD artifacts are updated immediately (SUCCESS). HIGH_VALUE artifacts are
    NOT modified: the request is logged as PENDING_APPROVAL for the Chief Curator.
    """
    action = "reconcile_provenance"
    norm_id = _normalise_artifact_id(artifact_id)
    if norm_id is None:
        return _failed(action, "Invalid artifact ID. Expected format ART-#### (e.g., ART-1042).")

    field = _clean_text(field_name).lower().replace(" ", "_")
    if field not in EDITABLE_FIELDS:
        return _failed(
            action,
            f"Field '{field_name}' cannot be reconciled. Allowed fields: {', '.join(EDITABLE_FIELDS)}.",
            artifact_id=norm_id,
        )

    value = _clean_text(new_value)
    if not value:
        return _failed(action, "A new value is required.", artifact_id=norm_id, field_name=field)
    if len(value) > MAX_TEXT_LEN:
        return _failed(action, f"New value exceeds {MAX_TEXT_LEN} characters.", artifact_id=norm_id)
    value_error = _validate_field_value(field, value)
    if value_error:
        return _failed(action, value_error, artifact_id=norm_id, field_name=field)

    reason = _clean_text(justification)
    if len(reason) < MIN_JUSTIFICATION_LEN:
        return _failed(
            action,
            "An archival justification (at least "
            f"{MIN_JUSTIFICATION_LEN} characters, e.g. a ledger or deed reference) is required.",
            artifact_id=norm_id,
            field_name=field,
        )
    if len(reason) > MAX_TEXT_LEN:
        return _failed(action, f"Justification exceeds {MAX_TEXT_LEN} characters.", artifact_id=norm_id)

    editor = _clean_text(updated_by) or "Curator"
    now = datetime.now(timezone.utc).isoformat()

    with get_connection(db_path) as conn:
        row = _fetch_artifact(conn, norm_id)
        if row is None:
            return _failed(action, f"No artifact found with ID {norm_id}.", artifact_id=norm_id)

        old_value = row[field]
        if old_value == value:
            return _failed(
                action,
                f"{field} of {norm_id} is already '{value}'. No change was made.",
                artifact_id=norm_id,
                field_name=field,
            )

        needs_approval = row["valuation_tier"] == APPROVAL_REQUIRED_TIER
        status = ActionStatus.PENDING_APPROVAL if needs_approval else ActionStatus.SUCCESS

        cur = conn.execute(
            """
            INSERT INTO correction_history (
                artifact_id, field_name, old_value, new_value,
                justification, updated_by, action_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (norm_id, field, old_value, value, reason, editor, status.value, now),
        )
        correction_id = cur.lastrowid

        if needs_approval:
            return _result(
                ActionStatus.PENDING_APPROVAL,
                action,
                f"{norm_id} is HIGH_VALUE. The change to {field} was NOT applied; "
                "it is queued for Chief Curator approval.",
                artifact_id=norm_id,
                field_name=field,
                old_value=old_value,
                proposed_value=value,
                correction_id=correction_id,
                applied=False,
            )

        # Column name comes from the EDITABLE_FIELDS whitelist, never from user text.
        conn.execute(f"UPDATE artifacts SET {field} = ? WHERE artifact_id = ?", (value, norm_id))
        resolved = conn.execute(
            """
            UPDATE provenance_conflicts SET status = 'RESOLVED'
            WHERE artifact_id = ? AND field_name = ? AND status = 'OPEN'
            """,
            (norm_id, field),
        ).rowcount

    return _result(
        ActionStatus.SUCCESS,
        action,
        f"Updated {field} of {norm_id} from '{old_value}' to '{value}' and logged the correction.",
        artifact_id=norm_id,
        field_name=field,
        old_value=old_value,
        new_value=value,
        correction_id=correction_id,
        resolved_conflicts=resolved,
        applied=True,
    )


@_safe("log_conservation_intake")
def log_conservation_intake(
    artifact_id: str,
    condition_issue: str,
    priority: str = "MEDIUM",
    reported_by: str = "Curator",
    db_path: str = DEFAULT_DB_PATH,
) -> Dict[str, Any]:
    """Create a conservation-intake ticket for an artifact."""
    action = "log_conservation_intake"
    norm_id = _normalise_artifact_id(artifact_id)
    if norm_id is None:
        return _failed(action, "Invalid artifact ID. Expected format ART-#### (e.g., ART-1042).")

    issue = _clean_text(condition_issue)
    if not issue:
        return _failed(action, "A description of the condition issue is required.", artifact_id=norm_id)
    if len(issue) > MAX_TEXT_LEN:
        return _failed(action, f"Condition issue exceeds {MAX_TEXT_LEN} characters.", artifact_id=norm_id)

    prio = _clean_text(priority).upper()
    if prio not in VALID_PRIORITIES:
        return _failed(
            action,
            f"Invalid priority '{priority}'. Must be one of: {', '.join(VALID_PRIORITIES)}.",
            artifact_id=norm_id,
        )

    reporter = _clean_text(reported_by) or "Curator"
    now = datetime.now(timezone.utc).isoformat()

    with get_connection(db_path) as conn:
        if _fetch_artifact(conn, norm_id) is None:
            return _failed(action, f"No artifact found with ID {norm_id}.", artifact_id=norm_id)
        cur = conn.execute(
            """
            INSERT INTO conservation_intakes (
                artifact_id, condition_issue, priority, reported_by, status, created_at
            ) VALUES (?, ?, ?, ?, 'LOGGED', ?)
            """,
            (norm_id, issue, prio, reporter, now),
        )
        intake_id = cur.lastrowid

    return _result(
        ActionStatus.SUCCESS,
        action,
        f"Conservation intake #{intake_id} logged for {norm_id} with {prio} priority.",
        artifact_id=norm_id,
        intake_id=intake_id,
        priority=prio,
        condition_issue=issue,
        intake_status="LOGGED",
    )


@_safe("get_correction_history")
def get_correction_history(artifact_id: str, db_path: str = DEFAULT_DB_PATH) -> Dict[str, Any]:
    """Return the dated correction audit trail for an artifact, oldest first."""
    action = "get_correction_history"
    norm_id = _normalise_artifact_id(artifact_id)
    if norm_id is None:
        return _failed(action, "Invalid artifact ID. Expected format ART-#### (e.g., ART-1042).")

    with get_connection(db_path) as conn:
        if _fetch_artifact(conn, norm_id) is None:
            return _failed(action, f"No artifact found with ID {norm_id}.", artifact_id=norm_id)
        rows = conn.execute(
            """
            SELECT correction_id, field_name, old_value, new_value, justification,
                   updated_by, action_status, created_at
            FROM correction_history
            WHERE artifact_id = ?
            ORDER BY created_at ASC, correction_id ASC
            """,
            (norm_id,),
        ).fetchall()

    return _result(
        ActionStatus.SUCCESS,
        action,
        f"{len(rows)} correction record(s) found for {norm_id}.",
        artifact_id=norm_id,
        count=len(rows),
        history=[dict(r) for r in rows],
    )


def notify_conservation_lab(artifact_id: str, subject: str, message: str) -> Dict[str, Any]:
    """Draft a notification to the conservation lab. SIMULATED: no email is ever sent."""
    action = "notify_conservation_lab"
    norm_id = _normalise_artifact_id(artifact_id)
    if norm_id is None:
        return _failed(action, "Invalid artifact ID. Expected format ART-#### (e.g., ART-1042).")

    subj = _clean_text(subject)
    body = _clean_text(message)
    if not subj or not body:
        return _failed(
            action,
            "Both a subject and a message body are required to draft a lab notification.",
            artifact_id=norm_id,
        )

    return _result(
        ActionStatus.SIMULATED,
        action,
        f"SIMULATED: notification for {norm_id} was drafted but NOT sent. "
        "No real email or external action occurred.",
        artifact_id=norm_id,
        draft={"to": "conservation-lab@museum.example", "subject": subj, "body": body},
        sent=False,
    )
