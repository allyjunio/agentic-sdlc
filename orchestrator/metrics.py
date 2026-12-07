import json
import sqlite3
from pathlib import Path
from typing import Dict, Any
from orchestrator.models import WorkflowState


class MetricsStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    scenario TEXT,
                    status TEXT,
                    latency_ms REAL,
                    retries INTEGER,
                    rollbacks INTEGER,
                    replans INTEGER,
                    mttr_sec REAL,
                    lineage_json TEXT
                )
            """)

    def save_run(self, state: WorkflowState, latency_ms: float) -> None:
        mttr = None
        if state.failure_timestamps and state.recovery_timestamps:
            pairs = zip(state.failure_timestamps, state.recovery_timestamps)
            deltas = [rec - fail for fail, rec in pairs if rec >= fail]
            mttr = sum(deltas) / len(deltas) if deltas else None

        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    state.run_id, state.scenario.value, state.status.value,
                    round(latency_ms, 2), state.retries, state.rollbacks,
                    state.replans, round(mttr, 3) if mttr is not None else None,
                    json.dumps([r.model_dump() for r in state.lineage], indent=2)
                )
            )

    def summary(self) -> Dict[str, Any]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT status, latency_ms, retries, rollbacks, replans, mttr_sec FROM runs"
            ).fetchall()
        total = len(rows)
        if not total:
            return {"total_runs": 0}
        successes = sum(1 for r in rows if r[0] == "COMPLETED")
        recoveries = [r[5] for r in rows if r[5] is not None]
        return {
            "total_runs": total,
            "success_rate_pct": round((successes / total) * 100, 1),
            "avg_latency_ms": round(sum(r[1] for r in rows) / total, 1),
            "total_retries": sum(r[2] for r in rows),
            "total_rollbacks": sum(r[3] for r in rows),
            "retry_run_rate_pct": round(sum(r[2] > 0 for r in rows) / total * 100, 1),
            "rollback_run_rate_pct": round(sum(r[3] > 0 for r in rows) / total * 100, 1),
            "total_replans": sum(r[4] for r in rows),
            "avg_mttr_sec": round(sum(recoveries) / len(recoveries), 3) if recoveries else None,
        }
