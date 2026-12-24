"""Safety primitives for running ALIA in an isolated NOVA sandbox."""

from __future__ import annotations

import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Dict


DEFAULT_PORT = 5051
DEFAULT_MODEL = "qwen2.5-coder:3b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"


class SandboxSafetyError(RuntimeError):
    """Raised when sandbox isolation requirements are not satisfied."""


def _reject_reparse_points(path: Path, label: str) -> None:
    """Reject symlinks, junctions, and other Windows reparse points in a path."""
    path = Path(path)

    if ".." in path.parts:
        raise SandboxSafetyError(f"{label} path cannot contain parent traversal.")

    absolute = Path(os.path.abspath(os.fspath(path)))
    current = Path(absolute.anchor)

    for part in absolute.parts[1:]:
        current = current / part

        try:
            info = current.lstat()
        except FileNotFoundError:
            break
        except OSError as exc:
            raise SandboxSafetyError(
                f"Cannot safely inspect {label} path."
            ) from exc

        attributes = getattr(info, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        is_junction = getattr(current, "is_junction", lambda: False)

        if (
            stat.S_ISLNK(info.st_mode)
            or bool(attributes & reparse_flag)
            or is_junction()
        ):
            raise SandboxSafetyError(
                f"{label} path cannot contain reparse points."
            )


def _reject_hard_links(path: Path, label: str) -> None:
    """Reject existing regular files with more than one hard link."""
    try:
        info = Path(path).lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SandboxSafetyError(
            f"Cannot safely inspect {label} file."
        ) from exc

    if stat.S_ISREG(info.st_mode) and getattr(info, "st_nlink", 1) != 1:
        raise SandboxSafetyError(
            f"{label} file must not have additional hard links."
        )


@dataclass(frozen=True)
class SandboxPaths:
    nova_root: Path
    alia_root: Path
    runtime_dir: Path
    database_path: Path
    production_database_path: Path

    @classmethod
    def create(cls, nova_root: Path, alia_root: Path, runtime_dir: Path):
        _reject_reparse_points(Path(nova_root), "NOVA project")
        _reject_reparse_points(Path(alia_root), "ALIA project")
        runtime_input = Path(runtime_dir)
        _reject_reparse_points(runtime_input, "Runtime")

        nova = Path(nova_root).resolve()
        alia = Path(alia_root).resolve()

        if not nova.is_dir() or not alia.is_dir():
            raise SandboxSafetyError(
                "NOVA or ALIA project directory does not exist."
            )

        if runtime_input.is_symlink():
            raise SandboxSafetyError("Runtime directory cannot be a symlink.")

        runtime = runtime_input.resolve()

        if not runtime.is_relative_to(nova) or runtime == nova:
            raise SandboxSafetyError("Runtime directory must be inside NOVA.")

        if runtime.is_relative_to(alia):
            raise SandboxSafetyError("Runtime directory cannot be inside ALIA.")

        if runtime.exists() and not runtime.is_dir():
            raise SandboxSafetyError("Runtime path must be a directory.")

        production_db = (alia / "alia_memory.db").resolve()
        sandbox_db = runtime / "alia_sandbox.db"

        _reject_reparse_points(sandbox_db, "Sandbox database")
        _reject_hard_links(sandbox_db, "Sandbox database")

        if sandbox_db == production_db or sandbox_db.resolve().is_relative_to(alia):
            raise SandboxSafetyError("Unsafe ALIA database path.")

        if sandbox_db.resolve() == (nova / "nova_cie.db").resolve():
            raise SandboxSafetyError("Cannot use the NOVA CIE database.")

        if sandbox_db.is_symlink():
            raise SandboxSafetyError("Sandbox database cannot be a symlink.")

        if sandbox_db.exists() and not sandbox_db.is_file():
            raise SandboxSafetyError("Sandbox database path must be a file.")

        return cls(
            nova,
            alia,
            runtime,
            sandbox_db,
            production_db,
        )

    def validate(self) -> None:
        _reject_reparse_points(self.nova_root, "NOVA project")
        _reject_reparse_points(self.alia_root, "ALIA project")
        _reject_reparse_points(self.runtime_dir, "Sandbox runtime")
        _reject_reparse_points(self.database_path, "Sandbox database")
        _reject_hard_links(self.database_path, "Sandbox database")

        if self.runtime_dir.is_symlink():
            raise SandboxSafetyError("Sandbox runtime cannot be a symlink.")

        runtime = self.runtime_dir.resolve()
        database_input = self.database_path
        database = database_input.resolve()
        alia = self.alia_root.resolve()
        nova = self.nova_root.resolve()

        if not runtime.is_relative_to(nova) or runtime == nova:
            raise SandboxSafetyError("Sandbox runtime path changed.")

        if runtime.is_relative_to(alia):
            raise SandboxSafetyError("Sandbox runtime entered the ALIA project.")

        if runtime.exists() and not runtime.is_dir():
            raise SandboxSafetyError("Sandbox runtime is not a directory.")

        expected_database = runtime / "alia_sandbox.db"
        if database != expected_database.resolve():
            raise SandboxSafetyError("Unexpected sandbox database path.")

        if database_input.is_symlink():
            raise SandboxSafetyError("Sandbox database cannot be a symlink.")

        if database.exists() and not database.is_file():
            raise SandboxSafetyError("Sandbox database path is not a file.")

        if database == self.production_database_path.resolve():
            raise SandboxSafetyError("Production database path detected.")

        if database.is_relative_to(alia):
            raise SandboxSafetyError("Database path entered the ALIA project.")

        if database == (nova / "nova_cie.db").resolve():
            raise SandboxSafetyError("NOVA CIE database path detected.")


def _windows_runtime_environment() -> Dict[str, str]:
    allowed = (
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMDATA",
        "COMSPEC",
    )
    return {
        name: os.environ[name]
        for name in allowed
        if os.environ.get(name)
    }


def build_sandbox_environment(
    paths: SandboxPaths,
    *,
    port: int = DEFAULT_PORT,
    model: str = DEFAULT_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
) -> Dict[str, str]:
    paths.validate()

    if (
        not isinstance(port, int)
        or isinstance(port, bool)
        or not 1024 <= port <= 65535
    ):
        raise SandboxSafetyError(
            "Sandbox port must be an integer from 1024 to 65535."
        )

    if not isinstance(model, str) or not model.strip():
        raise SandboxSafetyError("A model name is required.")

    if ollama_url != DEFAULT_OLLAMA_URL:
        raise SandboxSafetyError(
            "Only the approved local Ollama endpoint is permitted."
        )

    paths.runtime_dir.mkdir(parents=True, exist_ok=True)
    paths.validate()

    env = _windows_runtime_environment()
    env.update({
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "ALIA_DB_PATH": str(paths.database_path),
        "ALIA_HOST": "127.0.0.1",
        "ALIA_PORT": str(port),
        "ALIA_ALLOWED_HOSTS": "127.0.0.1,localhost,::1",
        "ALIA_OLLAMA_URL": DEFAULT_OLLAMA_URL,
        "ALIA_MODEL": model.strip(),
        "ALIA_USER_NAME": "NOVA SANDBOX",
        "ALIA_SECRET_KEY": secrets.token_urlsafe(48),
    })
    return env
