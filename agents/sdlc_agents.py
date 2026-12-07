"""Deterministic agents for the three documented demonstration scenarios."""
import ast
import os
import subprocess
import sys
from pathlib import Path

from orchestrator.models import ScenarioType, WorkflowState


class RequirementAgent:
    def run(self, state: WorkflowState) -> None:
        specifications = {
            ScenarioType.GREENFIELD: {
                "goal": "Create short links, redirect, count clicks, and support expiry",
                "acceptance": ["HTTP(S) URLs", "unique codes", "expiry", "click analytics"],
            },
            ScenarioType.BROWNFIELD: {
                "goal": "Add custom aliases and literal non-public IP blocking",
                "acceptance": ["preserve existing API", "unique aliases", "atomic click counter"],
            },
            ScenarioType.AMBIGUOUS: {
                "goal": "Prototype abuse controls for link creation",
                "acceptance": ["configured API key", "per-process sliding window", "creation audit events"],
            },
        }
        state.normalized_spec = specifications[state.scenario]
        if state.scenario == ScenarioType.AMBIGUOUS:
            state.ambiguity_score = 0.85
            state.clarifications = {
                "auth": "Require an externally configured API key for creation",
                "rate_limit": "60 creations per minute per client per process",
                "audit": "Log a structured creation event without storing the target URL",
            }


class CodebaseAgent:
    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, state: WorkflowState) -> None:
        modules = []
        for path in sorted(self.workspace.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            names = [node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
            modules.append({"file": path.name, "functions": names})
        state.impact_analysis = {
            "modules": modules,
            "data_flow": "creation -> SQLite link record -> redirect/click update -> analytics",
            "note": "The deterministic template replaces application files in an isolated run; it is not a general-purpose patch agent.",
        }


class ArchitectAgent:
    def run(self, state: WorkflowState) -> None:
        state.architecture_plan = {
            "risks": [
                "Redirect abuse and DNS names resolving to private addresses",
                "Per-process rate limiting does not coordinate across instances",
                "SQLite is a single-host prototype store",
                "Policy patterns are not a security or compliance certification",
            ],
        }

    def replan(self, state: WorkflowState, failure_context: dict) -> None:
        state.architecture_plan.setdefault("revisions", []).append({
            "reason": failure_context,
            "action": "Restore the isolated checkpoint and regenerate without the injected fault; rerun dependent checks.",
        })


class CoderAgent:
    def __init__(self, template_dir: Path, workspace: Path):
        self.template_dir = template_dir
        self.workspace = workspace

    def run(self, state: WorkflowState, inject_fault: bool = False) -> None:
        app = (self.template_dir / "app.py").read_text(encoding="utf-8")
        app = app.replace("REQUIRE_API_KEY = True", f"REQUIRE_API_KEY = {state.scenario == ScenarioType.AMBIGUOUS}", 1)
        app = app.replace("ENABLE_HARDENING = True", f"ENABLE_HARDENING = {state.scenario != ScenarioType.GREENFIELD}", 1)
        if inject_fault:
            app = 'API_SECRET = "demo_fault_1234567890"\n' + app
        (self.workspace / "app.py").write_text(app, encoding="utf-8")
        (self.workspace / "test_app.py").write_text(
            (self.template_dir / "test_app.py").read_text(encoding="utf-8"), encoding="utf-8"
        )
        state.generated_files = ["app.py", "test_app.py", "ENGINEERING_SUMMARY.md"]


class QAAgent:
    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self) -> dict:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_app.py"],
                cwd=self.workspace, capture_output=True, text=True, timeout=120, env=env,
            )
        except subprocess.TimeoutExpired:
            return {"passed": False, "summary": "Test run timed out after 120 seconds"}
        return {"passed": proc.returncode == 0, "summary": (proc.stdout + proc.stderr).strip()}


class DocsAgent:
    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, state: WorkflowState) -> None:
        text = (
            f"# Engineering Summary\n\nScenario: {state.scenario.value}\n\n"
            f"## Requirement and assumptions\n\n{state.raw_requirement}\n\n"
            f"Normalized specification: {state.normalized_spec}\n\nClarifications: {state.clarifications}\n\n"
            f"## Plan and rationale\n\n{state.architecture_plan}\n\n"
            f"## Impact and artifacts\n\n{state.impact_analysis}\n\n"
            "Artifacts: app.py, test_app.py, OpenAPI at /openapi.json, and this summary.\n\n"
            f"## Validation and trade-offs\n\n{state.architecture_plan.get('risks')}\n\n"
            f"Verification results and decision lineage are in the run audit. "
            f"Retries: {state.retries}; rollbacks: {state.rollbacks}; replans: {state.replans}.\n\n"
            "This is a deterministic demonstration, not an autonomous coding agent or production release. "
            "DNS names are not resolved for destination filtering; rate limits are per process. "
            "A human must review artifacts and production controls before deployment.\n"
        )
        (self.workspace / "ENGINEERING_SUMMARY.md").write_text(text, encoding="utf-8")
        state.docs_generated = ["ENGINEERING_SUMMARY.md"]
