import asyncio
import json
import shutil
import time
from pathlib import Path

from rich.console import Console
from rich.prompt import Confirm

from agents.sdlc_agents import ArchitectAgent, CodebaseAgent, CoderAgent, DocsAgent, QAAgent, RequirementAgent
from orchestrator.metrics import MetricsStore
from orchestrator.models import RunStatus, ScenarioType, WorkflowState
from orchestrator.policies import PolicyEngine
from orchestrator.rollback import WorkspaceCheckpoint

console = Console()

# Dependencies are executable: a node runs only after every predecessor passes.
GRAPH = {
    "requirements": (),
    "clarification": ("requirements",),
    "impact": ("clarification",),
    "architecture": ("impact",),
    "architecture_approval": ("architecture",),
    "implementation": ("architecture_approval",),
    "qa": ("implementation",),
    "documentation": ("implementation",),
    "policy": ("documentation",),
    "verification": ("qa", "policy"),
    "release_approval": ("verification",),
    "release": ("release_approval",),
}
CONTROLLED_FILES = ("app.py", "test_app.py", "ENGINEERING_SUMMARY.md")


class GateRejected(Exception):
    pass


class VerificationFailed(Exception):
    pass


class SDLCOrchestrator:
    def __init__(self, workspace: Path, audit_dir: Path, auto_approve: bool = False, max_retries: int = 2):
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self.workspace = workspace.resolve()
        self.audit_dir = audit_dir.resolve()
        if self.audit_dir == self.workspace or self.audit_dir.is_relative_to(self.workspace):
            raise ValueError("Audit directory must be outside the source workspace")
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self.auto_approve = auto_approve
        self.max_retries = max_retries
        self.metrics = MetricsStore(self.audit_dir / "telemetry.db")

    def _persist(self, state: WorkflowState) -> None:
        path = self.audit_dir / f"{state.run_id}_audit.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        temporary.replace(path)

    def _record(self, state: WorkflowState, node: str, action: str, status: str, details=None, parents=None,
                approver=None):
        record = state.record(node, "Orchestrator", action, status, details, approver, parents)
        self._persist(state)
        return record.event_id

    def _approve(self, state: WorkflowState, title: str, summary: str) -> str:
        console.print(f"\n[bold yellow]Approval: {title}[/bold yellow]\n{summary}")
        if self.auto_approve:
            return "auto-demo (not a human approval)"
        state.status = RunStatus.WAITING_HUMAN
        self._persist(state)
        approved = Confirm.ask("Approve and continue?", default=False)
        state.status = RunStatus.RUNNING
        if not approved:
            raise GateRejected(f"{title} rejected")
        return "interactive operator (identity unverified)"

    @staticmethod
    def _files(workspace: Path) -> dict[str, bytes]:
        files = {}
        for path in workspace.rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Symlink not permitted in run workspace: {path}")
            if path.is_file():
                files[path.relative_to(workspace).as_posix()] = path.read_bytes()
        return files

    async def run(self, scenario: ScenarioType, requirement: str, inject_fault: bool = False,
                  source_workspace: Path | None = None) -> WorkflowState:
        started = time.perf_counter()
        state = WorkflowState(scenario=scenario, raw_requirement=requirement)
        run_workspace = self.audit_dir / "runs" / state.run_id / "workspace"
        state.artifact_workspace = str(run_workspace)
        state.stage_status = {node: "PENDING" for node in GRAPH}
        checkpoint = None
        latest: dict[str, str] = {}
        attempts = 0
        failure_started = None
        workspace_dirty = False
        self._persist(state)
        try:
            source = (source_workspace or self.workspace).resolve()
            if not source.is_dir():
                raise FileNotFoundError(f"Source workspace not found: {source}")
            run_workspace.parent.mkdir(parents=True, exist_ok=False)
            shutil.copytree(
                source, run_workspace, symlinks=True,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", "*.db", "*.db-*"),
            )
            baseline = self._files(run_workspace)
            checkpoint = WorkspaceCheckpoint(run_workspace, CONTROLLED_FILES)
            req = RequirementAgent()
            impact = CodebaseAgent(run_workspace)
            architect = ArchitectAgent()
            coder = CoderAgent(self.workspace, run_workspace)
            qa = QAAgent(run_workspace)
            docs = DocsAgent(run_workspace)
            policy = PolicyEngine(run_workspace)
            self._record(state, "workflow", "started", "RUNNING", {"graph": GRAPH})

            async def execute(node: str) -> dict:
                nonlocal attempts, failure_started, workspace_dirty
                if node == "requirements":
                    req.run(state)
                    return {"spec": state.normalized_spec, "ambiguity_score": state.ambiguity_score}
                if node == "clarification":
                    if state.ambiguity_score >= 0.6:
                        approver = self._approve(state, "Clarify assumptions", json.dumps(state.clarifications))
                        return {"approval": approver, "assumptions": state.clarifications}
                    return {"skipped": "No ambiguous assumptions identified"}
                if node == "impact":
                    if scenario == ScenarioType.GREENFIELD:
                        return {"skipped": "Greenfield scenario"}
                    impact.run(state)
                    return state.impact_analysis
                if node == "architecture":
                    architect.run(state)
                    state.architecture_plan["workflow_graph"] = GRAPH
                    return state.architecture_plan
                if node == "architecture_approval":
                    return {"approval": self._approve(state, "Architecture and risk", json.dumps(state.architecture_plan))}
                if node == "implementation":
                    attempts += 1
                    workspace_dirty = True
                    coder.run(state, inject_fault=inject_fault and attempts == 1)
                    return {"attempt": attempts, "files": state.generated_files}
                if node == "qa":
                    result = await asyncio.to_thread(qa.run)
                    state.test_results = result
                    return result
                if node == "documentation":
                    docs.run(state)
                    return {"files": state.docs_generated}
                if node == "policy":
                    current = self._files(run_workspace)
                    changed = sorted(name for name in baseline.keys() | current.keys()
                                     if baseline.get(name) != current.get(name))
                    unexpected = sorted(set(changed) - set(CONTROLLED_FILES))
                    findings = policy.evaluate_files(sorted(set(changed) | set(CONTROLLED_FILES)))
                    if unexpected:
                        from orchestrator.models import PolicyViolation
                        findings.append(PolicyViolation(rule_id="UNAPPROVED_CHANGE", severity="CRITICAL",
                                                        file_path=", ".join(unexpected),
                                                        message="Change outside the approved file set"))
                    state.security_findings = findings
                    return {"changed_files": changed, "findings": [item.model_dump() for item in findings]}
                if node == "verification":
                    if not state.test_results.get("passed") or any(
                        finding.severity in ("HIGH", "CRITICAL") for finding in state.security_findings
                    ):
                        raise VerificationFailed("QA or policy gate failed")
                    if failure_started is not None:
                        state.recovery_timestamps.append(time.time())
                        failure_started = None
                    return {"qa": "passed", "policy": "passed"}
                if node == "release_approval":
                    return {"approval": self._approve(state, "Release readiness",
                                                       f"Tests: {state.test_results.get('summary')}\n"
                                                       f"Artifacts: {run_workspace}")}
                return {"artifact_workspace": str(run_workspace), "note": "Reviewable artifacts only; no deployment performed"}

            while state.stage_status["release"] != "PASSED":
                ready = [node for node, deps in GRAPH.items()
                         if state.stage_status[node] == "PENDING"
                         and all(state.stage_status[dep] == "PASSED" for dep in deps)]
                if not ready:
                    raise RuntimeError("Workflow graph is blocked or cyclic")
                for node in ready:
                    state.stage_status[node] = "RUNNING"
                    self._record(state, node, "entry", "RUNNING", parents=[latest[d] for d in GRAPH[node]])
                results = await asyncio.gather(*(execute(node) for node in ready), return_exceptions=True)
                retry = False
                for node, result in zip(ready, results):
                    if isinstance(result, BaseException):
                        state.stage_status[node] = "FAILED"
                        latest[node] = self._record(state, node, "exit", "FAILED", {"error": str(result)},
                                                    parents=[latest[d] for d in GRAPH[node]])
                        if isinstance(result, VerificationFailed):
                            if failure_started is None:
                                failure_started = time.time()
                                state.failure_timestamps.append(failure_started)
                            checkpoint.restore()
                            state.rollbacks += 1
                            workspace_dirty = False
                            self._record(state, node, "rollback", "PASSED", {"attempt": attempts}, [latest[node]])
                            if state.retries >= self.max_retries:
                                raise GateRejected("Verification failed and retries are exhausted")
                            state.retries += 1
                            state.replans += 1
                            feedback = {"tests": state.test_results,
                                        "policy": [finding.model_dump() for finding in state.security_findings]}
                            architect.replan(state, feedback)
                            replan = self._record(state, "architecture", "replan", "PASSED", feedback, [latest[node]])
                            latest["architecture"] = replan
                            for descendant in ("architecture_approval", "implementation", "qa", "documentation", "policy", "verification",
                                               "release_approval", "release"):
                                state.stage_status[descendant] = "PENDING"
                            retry = True
                            continue
                        raise result
                    state.stage_status[node] = "PASSED"
                    latest[node] = self._record(state, node, "exit", "PASSED", result,
                                                [latest[d] for d in GRAPH[node]], result.get("approval"))
                if retry:
                    continue
            state.status = RunStatus.COMPLETED
            self._record(state, "workflow", "completed", "COMPLETED", parents=[latest["release"]])
        except GateRejected as exc:
            if checkpoint and workspace_dirty:
                try:
                    checkpoint.restore()
                    state.rollbacks += 1
                except Exception as rollback_exc:
                    state.status = RunStatus.FAILED
                    state.safe_stop_reason = f"{exc}; rollback failed: {rollback_exc}"
                    self._record(state, "workflow", "failed", "FAILED", {"reason": state.safe_stop_reason})
                    return state
            state.status = RunStatus.SAFE_STOPPED
            state.safe_stop_reason = str(exc)
            self._record(state, "workflow", "safe_stop", "SAFE_STOPPED", {"reason": str(exc)})
        except Exception as exc:
            state.status = RunStatus.FAILED
            state.safe_stop_reason = f"{type(exc).__name__}: {exc}"
            if checkpoint and workspace_dirty:
                try:
                    checkpoint.restore()
                    state.rollbacks += 1
                except Exception as rollback_exc:
                    state.safe_stop_reason += f"; rollback failed: {rollback_exc}"
            self._record(state, "workflow", "failed", "FAILED", {"reason": state.safe_stop_reason})
        finally:
            self.metrics.save_run(state, (time.perf_counter() - started) * 1000)
            self._persist(state)
        return state
