from __future__ import annotations
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
import uuid


class RunStatus(str, Enum):
    RUNNING = "RUNNING"
    WAITING_HUMAN = "WAITING_HUMAN"
    COMPLETED = "COMPLETED"
    SAFE_STOPPED = "SAFE_STOPPED"
    FAILED = "FAILED"


class ScenarioType(str, Enum):
    GREENFIELD = "greenfield"
    BROWNFIELD = "brownfield"
    AMBIGUOUS = "ambiguous"


class LineageRecord(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    stage: str
    agent: str
    action: str
    status: str
    parent_event_ids: List[str] = Field(default_factory=list)
    human_approver: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class PolicyViolation(BaseModel):
    rule_id: str
    severity: str  # LOW, MEDIUM, HIGH, CRITICAL
    file_path: str
    message: str


class WorkflowState(BaseModel):
    run_id: str = Field(default_factory=lambda: f"run-{uuid.uuid4().hex}")
    scenario: ScenarioType
    raw_requirement: str
    status: RunStatus = RunStatus.RUNNING
    normalized_spec: Dict[str, Any] = Field(default_factory=dict)
    ambiguity_score: float = 0.0
    clarifications: Dict[str, str] = Field(default_factory=dict)
    impact_analysis: Dict[str, Any] = Field(default_factory=dict)
    architecture_plan: Dict[str, Any] = Field(default_factory=dict)
    generated_files: List[str] = Field(default_factory=list)
    test_results: Dict[str, Any] = Field(default_factory=dict)
    security_findings: List[PolicyViolation] = Field(default_factory=list)
    docs_generated: List[str] = Field(default_factory=list)
    lineage: List[LineageRecord] = Field(default_factory=list)
    retries: int = 0
    rollbacks: int = 0
    replans: int = 0
    failure_timestamps: List[float] = Field(default_factory=list)
    recovery_timestamps: List[float] = Field(default_factory=list)
    last_good_commit: Optional[str] = None
    safe_stop_reason: Optional[str] = None
    artifact_workspace: Optional[str] = None
    stage_status: Dict[str, str] = Field(default_factory=dict)

    def record(self, stage: str, agent: str, action: str, status: str,
               details: Optional[Dict[str, Any]] = None,
               human_approver: Optional[str] = None,
               parent_event_ids: Optional[List[str]] = None) -> LineageRecord:
        parents = parent_event_ids if parent_event_ids is not None else ([self.lineage[-1].event_id] if self.lineage else [])
        rec = LineageRecord(
            stage=stage, agent=agent, action=action, status=status,
            parent_event_ids=parents, human_approver=human_approver,
            details=details or {}
        )
        self.lineage.append(rec)
        return rec
