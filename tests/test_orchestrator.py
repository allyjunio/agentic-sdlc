import asyncio
import json
import shutil
from pathlib import Path

import pytest

from agents.sdlc_agents import QAAgent
from orchestrator.engine import GRAPH, SDLCOrchestrator
from orchestrator.models import RunStatus, ScenarioType
from orchestrator.policies import PolicyEngine

TEMPLATE = Path(__file__).resolve().parents[1] / "workspace"


@pytest.fixture
def source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("app.py", "test_app.py"):
        shutil.copyfile(TEMPLATE / name, source / name)
    (source / "notes.txt").write_text("do not delete", encoding="utf-8")
    return source


def run(orch, scenario=ScenarioType.GREENFIELD, **kwargs):
    return asyncio.run(orch.run(scenario, "Example requirement", **kwargs))


def test_graph_has_complete_dependencies_and_no_cycles():
    remaining = set(GRAPH)
    completed = set()
    while remaining:
        ready = {node for node in remaining if set(GRAPH[node]) <= completed}
        assert ready, f"Blocked graph: {remaining}"
        remaining -= ready
        completed |= ready
    assert set(GRAPH["verification"]) == {"qa", "policy"}
    assert set(GRAPH["qa"]) == set(GRAPH["documentation"]) == {"implementation"}


def test_fault_recovery_and_lineage(source, tmp_path):
    before = {path.name: path.read_bytes() for path in source.iterdir()}
    orch = SDLCOrchestrator(source, tmp_path / "audit", auto_approve=True)
    state = run(orch, ScenarioType.BROWNFIELD, inject_fault=True)
    assert state.status == RunStatus.COMPLETED, state.safe_stop_reason
    assert (state.retries, state.rollbacks, state.replans) == (1, 1, 1)
    assert len(state.failure_timestamps) == len(state.recovery_timestamps) == 1
    assert before == {path.name: path.read_bytes() for path in source.iterdir()}
    audit = json.loads((tmp_path / "audit" / f"{state.run_id}_audit.json").read_text())
    assert audit["status"] == "COMPLETED"
    assert "API_SECRET" not in (Path(state.artifact_workspace) / "app.py").read_text()
    verification = next(event for event in state.lineage
                        if event.stage == "verification" and event.action == "exit" and event.status == "PASSED")
    parent_stages = {event.stage for event in state.lineage if event.event_id in verification.parent_event_ids}
    assert parent_stages == {"qa", "policy"}
    approvals = [event for event in state.lineage if event.stage == "architecture_approval" and event.status == "PASSED"]
    assert len(approvals) == 2
    assert all("not a human approval" in event.human_approver for event in approvals)
    assert orch.metrics.summary()["retry_run_rate_pct"] == 100


def test_exhaustion_safe_stops_and_keeps_source(source, tmp_path, monkeypatch):
    monkeypatch.setattr(QAAgent, "run", lambda self: {"passed": False, "summary": "intentional failure"})
    orch = SDLCOrchestrator(source, tmp_path / "audit", auto_approve=True, max_retries=1)
    state = run(orch)
    assert state.status == RunStatus.SAFE_STOPPED
    assert state.retries == 1
    assert state.rollbacks == 2
    assert "exhausted" in state.safe_stop_reason
    assert (source / "notes.txt").read_text() == "do not delete"
    assert (Path(state.artifact_workspace) / "app.py").read_bytes() == (source / "app.py").read_bytes()
    assert orch.metrics.summary()["avg_mttr_sec"] is None


def test_rejected_approval_stops(source, tmp_path, monkeypatch):
    monkeypatch.setattr("orchestrator.engine.Confirm.ask", lambda *args, **kwargs: False)
    orch = SDLCOrchestrator(source, tmp_path / "audit")
    state = run(orch, ScenarioType.AMBIGUOUS)
    assert state.status == RunStatus.SAFE_STOPPED
    assert "Clarify assumptions" in state.safe_stop_reason
    assert state.stage_status["implementation"] == "PENDING"
    assert (source / "notes.txt").exists()


def test_unexpected_error_is_recorded(source, tmp_path, monkeypatch):
    def fail(_self):
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(QAAgent, "run", fail)
    orch = SDLCOrchestrator(source, tmp_path / "audit", auto_approve=True)
    state = run(orch)
    assert state.status == RunStatus.FAILED
    assert "unexpected failure" in state.safe_stop_reason
    assert json.loads((tmp_path / "audit" / f"{state.run_id}_audit.json").read_text())["status"] == "FAILED"


def test_policy_rejects_escape_and_secret(source):
    (source / "bad.py").write_text('API_SECRET = "fault_123456789012345"', encoding="utf-8")
    findings = PolicyEngine(source).evaluate_files(["../outside", "bad.py"])
    assert {finding.rule_id for finding in findings} == {"RESTRICTED_PATH_ACCESS", "HARDCODED_SECRET"}


def test_policy_scans_unchanged_generated_files(source, tmp_path):
    with (source / "test_app.py").open("a", encoding="utf-8") as file:
        file.write('\nAPI_SECRET = "fault_123456789012345"\n')
    state = run(SDLCOrchestrator(source, tmp_path / "audit", auto_approve=True, max_retries=0))
    assert state.status == RunStatus.SAFE_STOPPED
    assert any(finding.rule_id == "HARDCODED_SECRET" for finding in state.security_findings)


def test_rejects_symlink_source(source, tmp_path):
    (source / "external").symlink_to(tmp_path, target_is_directory=True)
    state = run(SDLCOrchestrator(source, tmp_path / "audit", auto_approve=True))
    assert state.status == RunStatus.FAILED
    assert "Symlink" in state.safe_stop_reason
