"""Versioned SQLite repair history store.

Stores one row per verified repair attempt with structured fields only.
No free-text fields originating from a model are persisted here.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

SCHEMA_VERSION = 1

FAILED_CLASSIFICATIONS = frozenset({"worse", "no_change"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS repair_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    layer INTEGER NOT NULL,
    defect_class TEXT NOT NULL,
    region TEXT NOT NULL,
    proposed_action TEXT NOT NULL,
    validated_action TEXT NOT NULL,
    verifier_score REAL,
    classification TEXT NOT NULL,
    tolerance_used REAL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_repair_attempts_job_class
    ON repair_attempts (job_id, defect_class, id DESC);

CREATE INDEX IF NOT EXISTS idx_repair_attempts_class
    ON repair_attempts (defect_class, id DESC);
"""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _encode_actions(actions: Sequence[str] | str) -> str:
    if isinstance(actions, str):
        return json.dumps([actions]) if actions else "[]"
    return json.dumps([str(item) for item in actions])


def _decode_actions(raw: str) -> tuple[str, ...]:
    if not raw:
        return ()
    data = json.loads(raw)
    if isinstance(data, list):
        return tuple(str(item) for item in data)
    return (str(data),)


@dataclass(frozen=True)
class RepairAttempt:
    id: int | None
    job_id: str
    layer: int
    defect_class: str
    region: str
    proposed_action: tuple[str, ...]
    validated_action: tuple[str, ...]
    verifier_score: float | None
    classification: str
    tolerance_used: float | None
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "job_id": self.job_id,
            "layer": self.layer,
            "defect_class": self.defect_class,
            "region": self.region,
            "proposed_action": list(self.proposed_action),
            "validated_action": list(self.validated_action),
            "verifier_score": self.verifier_score,
            "classification": self.classification,
            "tolerance_used": self.tolerance_used,
            "created_at": self.created_at,
        }


class RepairHistoryStore:
    """SQLite persistence for bounded-context repair history and repeat guards."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            existing = conn.execute(
                "SELECT version FROM schema_meta WHERE version = ?",
                (SCHEMA_VERSION,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO schema_meta (version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, _now_iso()),
                )
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def schema_version(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_meta").fetchone()
            return int(row["v"]) if row and row["v"] is not None else 0

    def record_attempt(
        self,
        *,
        job_id: str,
        layer: int,
        defect_class: str,
        region: str,
        proposed_action: Sequence[str] | str,
        validated_action: Sequence[str] | str,
        verifier_score: float | None,
        classification: str,
        tolerance_used: float | None,
        created_at: str | None = None,
    ) -> RepairAttempt:
        ts = created_at or _now_iso()
        proposed_tuple = (
            (proposed_action,)
            if isinstance(proposed_action, str)
            else tuple(str(a) for a in proposed_action)
        )
        validated_tuple = (
            (validated_action,)
            if isinstance(validated_action, str)
            else tuple(str(a) for a in validated_action)
        )
        score_val = float(verifier_score) if verifier_score is not None else None
        tol_val = float(tolerance_used) if tolerance_used is not None else None

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO repair_attempts (
                    job_id,
                    layer,
                    defect_class,
                    region,
                    proposed_action,
                    validated_action,
                    verifier_score,
                    classification,
                    tolerance_used,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(job_id),
                    int(layer),
                    str(defect_class),
                    str(region),
                    _encode_actions(proposed_tuple),
                    _encode_actions(validated_tuple),
                    score_val,
                    str(classification),
                    tol_val,
                    ts,
                ),
            )
            row_id = int(cursor.lastrowid)

        return RepairAttempt(
            id=row_id,
            job_id=str(job_id),
            layer=int(layer),
            defect_class=str(defect_class),
            region=str(region),
            proposed_action=proposed_tuple,
            validated_action=validated_tuple,
            verifier_score=score_val,
            classification=str(classification),
            tolerance_used=tol_val,
            created_at=ts,
        )

    @staticmethod
    def _row_to_attempt(row: sqlite3.Row) -> RepairAttempt:
        return RepairAttempt(
            id=int(row["id"]),
            job_id=str(row["job_id"]),
            layer=int(row["layer"]),
            defect_class=str(row["defect_class"]),
            region=str(row["region"]),
            proposed_action=_decode_actions(str(row["proposed_action"])),
            validated_action=_decode_actions(str(row["validated_action"])),
            verifier_score=(
                float(row["verifier_score"])
                if row["verifier_score"] is not None
                else None
            ),
            classification=str(row["classification"]),
            tolerance_used=(
                float(row["tolerance_used"])
                if row["tolerance_used"] is not None
                else None
            ),
            created_at=str(row["created_at"]),
        )

    def recent_attempts(
        self,
        defect_class: str,
        *,
        limit: int = 5,
        job_id: str | None = None,
    ) -> list[RepairAttempt]:
        """Return up to `limit` most recent attempts for `defect_class` (oldest->newest)."""
        if limit <= 0:
            return []
        with self._connect() as conn:
            if job_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM repair_attempts
                    WHERE defect_class = ? AND job_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (defect_class, job_id, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM repair_attempts
                    WHERE defect_class = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (defect_class, int(limit)),
                ).fetchall()
        return [self._row_to_attempt(r) for r in reversed(rows)]

    def failed_actions(
        self,
        *,
        job_id: str,
        defect_class: str,
        region: str,
    ) -> list[str]:
        """Scoped to one job because filament, geometry, and thermal state are constant within a print but differ across prints."""
        placeholders = ",".join("?" for _ in FAILED_CLASSIFICATIONS)
        params: list[Any] = [job_id, defect_class, region, *sorted(FAILED_CLASSIFICATIONS)]
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT validated_action, proposed_action
                FROM repair_attempts
                WHERE job_id = ? AND defect_class = ? AND region = ?
                  AND classification IN ({placeholders})
                ORDER BY id ASC
                """,
                params,
            ).fetchall()

        seen: set[str] = set()
        actions: list[str] = []
        for row in rows:
            cmds = _decode_actions(str(row["validated_action"])) or _decode_actions(
                str(row["proposed_action"])
            )
            for cmd in cmds:
                if cmd not in seen:
                    seen.add(cmd)
                    actions.append(cmd)
        return actions
