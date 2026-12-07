"""Restore only explicitly controlled files in a uniquely created run workspace."""
from pathlib import Path


class WorkspaceCheckpoint:
    def __init__(self, workspace: Path, paths: tuple[str, ...]):
        self.workspace = workspace.resolve()
        self.contents = {}
        for name in paths:
            path = self.workspace / name
            if path.is_symlink() or path.parent != self.workspace:
                raise ValueError(f"Unsafe checkpoint path: {name}")
            self.contents[name] = path.read_bytes() if path.exists() else None

    def restore(self) -> None:
        for name, content in self.contents.items():
            path = self.workspace / name
            if path.is_symlink() or path.parent != self.workspace:
                raise ValueError(f"Unsafe restore path: {name}")
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content)
