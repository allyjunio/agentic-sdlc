import argparse
import asyncio
from pathlib import Path
from rich.console import Console
from rich.table import Table
from orchestrator.engine import SDLCOrchestrator
from orchestrator.models import RunStatus, ScenarioType

console = Console()

SCENARIOS = {
    ScenarioType.GREENFIELD: "Build a URL shortener with POST /api/v1/urls, GET /{code}, analytics, and TTL.",
    ScenarioType.BROWNFIELD: "Add custom aliases, an atomic click counter, and non-public literal IP URL blocking.",
    ScenarioType.AMBIGUOUS: "Make the URL shortener enterprise-ready and protect it from abuse.",
}


async def main():
    parser = argparse.ArgumentParser(description="Agentic SDLC Orchestrator CLI")
    parser.add_argument("--scenario", choices=["greenfield", "brownfield", "ambiguous", "all"], default="all")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve HITL gates for CI/demo")
    parser.add_argument("--inject-fault", action="store_true", help="Inject a secret leak on attempt 1 to demo rollback")
    parser.add_argument("--workspace", type=Path, default=Path("workspace"), help="Source template workspace")
    parser.add_argument("--audit-dir", type=Path, default=Path("audit_logs"), help="Audit and isolated run directory")
    args = parser.parse_args()

    orch = SDLCOrchestrator(args.workspace, args.audit_dir, auto_approve=args.auto_approve)
    targets = list(SCENARIOS.keys()) if args.scenario == "all" else [ScenarioType(args.scenario)]

    source = None
    for sc in targets:
        fault = args.inject_fault and (sc == ScenarioType.BROWNFIELD or args.scenario != "all")
        state = await orch.run(sc, SCENARIOS[sc], inject_fault=fault, source_workspace=source)
        console.print(f"{state.run_id}: {state.status.value}; artifacts: {state.artifact_workspace}")
        if state.status != RunStatus.COMPLETED:
            console.print(f"[red]{state.safe_stop_reason}[/red]")
            return 1
        if args.scenario == "all":
            source = Path(state.artifact_workspace)

    summary = orch.metrics.summary()
    table = Table(title="Orchestrator Reliability Metrics")
    for k in summary.keys():
        table.add_column(k)
    table.add_row(*[str(v) for v in summary.values()])
    console.print("\n", table)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
