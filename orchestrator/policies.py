import re
from pathlib import Path

from orchestrator.models import PolicyViolation

SECRET_PATTERNS = [
    (r"(?i)(api_key|secret|password|token)\s*=\s*['\"][A-Za-z0-9_\-]{12,}['\"]", "HARDCODED_SECRET"),
    (r"AKIA[0-9A-Z]{16}", "AWS_ACCESS_KEY"),
]
DANGEROUS_PATTERNS = [
    (r"\beval\s*\(", "UNSAFE_EVAL"),
    (r"\bexec\s*\(", "UNSAFE_EXEC"),
    (r"subprocess\.(run|Popen)\(.*shell\s*=\s*True", "SHELL_INJECTION"),
]


class PolicyEngine:
    def __init__(self, workspace_root: Path, max_files_per_change: int = 10):
        self.workspace_root = workspace_root.resolve()
        self.max_files_per_change = max_files_per_change

    def evaluate_files(self, rel_paths: list[str]) -> list[PolicyViolation]:
        violations = []
        if len(rel_paths) > self.max_files_per_change:
            violations.append(PolicyViolation(rule_id="CHANGE_CONTROL_BLAST_RADIUS", severity="HIGH",
                                              file_path="*", message="Change exceeds the file limit"))
        for rel in rel_paths:
            path = self.workspace_root / rel
            resolved = path.resolve()
            if (Path(rel).is_absolute() or not resolved.is_relative_to(self.workspace_root)
                    or path.is_symlink() or any(p in (".git", ".env", "orchestrator") for p in Path(rel).parts)):
                violations.append(PolicyViolation(rule_id="RESTRICTED_PATH_ACCESS", severity="CRITICAL",
                                                  file_path=rel, message="Protected or out-of-workspace path"))
                continue
            if not path.exists():
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except (UnicodeError, OSError) as exc:
                violations.append(PolicyViolation(rule_id="UNREADABLE_FILE", severity="HIGH",
                                                  file_path=rel, message=str(exc)))
                continue
            for pattern, rule_id in SECRET_PATTERNS + DANGEROUS_PATTERNS:
                if re.search(pattern, content):
                    violations.append(PolicyViolation(rule_id=rule_id, severity="CRITICAL" if (pattern, rule_id) in SECRET_PATTERNS else "HIGH",
                                                      file_path=rel, message=f"Policy pattern detected: {rule_id}"))
        return violations
