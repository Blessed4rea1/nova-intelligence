"""Configuration isolation for running a test copy of ALIA from NOVA.

What this does: starts ALIA as a separate process with its own database, a
clean environment, local-only AI, automatic memory saving off, and no secrets
inherited from NOVA. It refuses to start if any Stage 1 rule in adapter_spec.py
is broken, and launcher.py stops ALIA if anything changes these settings later.

What this does NOT do: contain untrusted code. ALIA runs as the current user and
can read and write the same files, start programs and open network connections.
Use a separate account, virtual machine or container for code you don't trust.
"""

from __future__ import annotations

import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Dict

from .adapter_spec import IMMUTABLE, LOCAL_AI_URL, LOCAL_ONLY, check_isolation


DEFAULT_PORT = 5051
DEFAULT_MODEL = "qwen2.5-coder:3b"
DEFAULT_OLLAMA_URL = LOCAL_AI_URL

# Blank values, so that ALIA has no cloud key to use. An empty variable also wins
# over a settings file that only fills in variables that are not set.
BLANKED_SECRETS = (
    "GROQ_API_KEY",
    "MISTRAL_API_KEY",
    "NVIDIA_API_KEY",
    "ALIA_NVIDIA_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "AZURE_OPENAI_AUTH_TOKEN",
    "AZURE_INFERENCE_CREDENTIAL",
    "AZURE_CLIENT_SECRET",
    "ALIA_OWNER_PASSWORD_HASH",
)

# ALIA's own defaults, fixed so that a settings file can't loosen them.
LIMITS = {
    "ALIA_LOGIN_MAX_ATTEMPTS": "5",
    "ALIA_LOGIN_GLOBAL_MAX_ATTEMPTS": "50",
    "ALIA_LOGIN_WINDOW_SECONDS": "900",
    "ALIA_CHAT_RATE_PER_MINUTE": "20",
    "ALIA_PASSWORD_HASH_ITERATIONS": "600000",
}

# Set here on top of the Stage 1 settings; none is copied from the parent process.
HARNESS_SETTINGS = (
    "ALIA_PORT",
    "ALIA_ALLOWED_HOSTS",
    "ALIA_TRUSTED_PROXY_HOPS",
    "ALIA_USER_NAME",
    "ALIA_SECRET_KEY",
    # Older names that ALIA still accepts. The current names take priority.
    "ALIA_CHAT_PROVIDER",
    "ALIA_MODEL",
    "ALIA_OLLAMA_URL",
    *LIMITS,
)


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
    env.update(IMMUTABLE)
    env.update(LOCAL_ONLY)
    env.update({name: "" for name in BLANKED_SECRETS})
    env.update(LIMITS)
    env.update({
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",  # leave ALIA's own folder untouched
        "ALIA_DB_PATH": str(paths.database_path),
        "ALIA_PORT": str(port),
        "ALIA_ALLOWED_HOSTS": "127.0.0.1,localhost,::1",
        "ALIA_TRUSTED_PROXY_HOPS": "0",
        "ALIA_AI_MODEL": model.strip(),
        "ALIA_EXTRACTION_MODEL": model.strip(),
        "ALIA_CHAT_PROVIDER": IMMUTABLE["ALIA_AI_PROVIDER"],
        "ALIA_MODEL": model.strip(),
        "ALIA_OLLAMA_URL": DEFAULT_OLLAMA_URL,
        "ALIA_USER_NAME": "NOVA SANDBOX",
        "ALIA_SECRET_KEY": secrets.token_urlsafe(48),
    })

    violations = check_isolation(
        env,
        paths.alia_root,
        paths.runtime_dir,
        protected_paths=(
            paths.production_database_path,
            paths.nova_root / "nova_cie.db",
        ),
        harness_settings=HARNESS_SETTINGS,
    )
    if violations:
        raise SandboxSafetyError(
            "Sandbox isolation rules failed: " + "; ".join(violations)
        )
    return env
