"""Bridge the local CLI to the configured Docker audit and sandbox services."""

import hashlib
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from uuid import uuid4

_ROOT = Path(__file__).resolve().parent.parent

# Terminate only the Uvicorn process belonging to this temporary evaluation.
_STOP = """
import os, signal, sys, time
from pathlib import Path
directory = Path(sys.argv[1])
pid_file = directory / "sandbox.pid"
if pid_file.is_file():
    pid = int(pid_file.read_text(encoding="ascii"))
    proc = Path(f"/proc/{pid}")
    try:
        cmd = (proc / "cmdline").read_bytes()
        if b"evals.sandbox" in cmd and (proc / "cwd").resolve() == directory:
            os.kill(pid, signal.SIGTERM)
            for _ in range(600):
                if not proc.exists():
                    break
                time.sleep(0.1)
    except (FileNotFoundError, ProcessLookupError):
        pass
"""
_CLEAN = """
import re, shutil, sys
from pathlib import Path
path = Path(sys.argv[1])
if path.parent != Path("/tmp") or not re.fullmatch(r"pr-auditor-evals-[0-9a-f]{16}", path.name):
    raise ValueError("Invalid evaluation workspace")
if path.is_dir():
    shutil.rmtree(path)
"""


def bundle(resume: Path | None) -> tuple[bytes, str]:
    folders = {"app": _ROOT / "backend" / "app", "evals": _ROOT / "evals"}
    output = io.BytesIO()
    identity = hashlib.sha256()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for target, folder in folders.items():
            files = list(folder.rglob("*.py")) if target == "app" else list(folder.glob("*.py"))
            if target == "evals":
                files.extend(folder / name for name in ("dataset.jsonl", "dataset.sha256"))
            for path in sorted(files):
                name = f"{target}/{path.relative_to(folder).as_posix()}"
                content = path.read_bytes()
                identity.update(name.encode("utf-8") + b"\0" + hashlib.sha256(content).digest())
                entry = tarfile.TarInfo(name)
                entry.size = len(content)
                entry.mode = 0o644
                archive.addfile(entry, io.BytesIO(content))
        if resume is not None:
            for path in sorted(resume.glob("*_cold.json")):
                content = path.read_bytes()
                entry = tarfile.TarInfo(f"evals/resume/{path.name}")
                entry.size = len(content)
                entry.mode = 0o644
                archive.addfile(entry, io.BytesIO(content))
    revision = subprocess.run(
        ["git", "-C", str(_ROOT), "rev-parse", "--short", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    return output.getvalue(), f"{revision.stdout.strip() or 'unknown'}+{identity.hexdigest()}"


def docker_benchmark(arguments: list[str], resume: Path | None = None) -> int:
    api = os.environ.get("AUDIT_EVAL_API_CONTAINER", "pr-sql-auditor-api-1")
    sandbox = os.environ.get("AUDIT_EVAL_SANDBOX_CONTAINER", "pr-sql-auditor-sandbox-health-1")
    if api == sandbox:
        raise ValueError(
            "The application and isolated PostgreSQL runner must use separate containers"
        )

    fast = os.environ.get("AUDIT_EVAL_FAST_MODEL")
    strong = os.environ.get("AUDIT_EVAL_STRONG_MODEL")
    if (fast is None) != (strong is None) or (
        fast is not None and strong is not None and (not fast.strip() or not strong.strip())
    ):
        raise ValueError("Provide both evaluation model overrides")
    model_environment = (
        ["-e", f"LLM_FAST_MODEL={fast}", "-e", f"LLM_STRONG_MODEL={strong}"]
        if fast and strong
        else []
    )

    tag = uuid4().hex[:16]
    target = f"/tmp/pr-auditor-evals-{tag}"
    socket = f"/run/sandbox-health/evals-{tag}.sock"
    material, revision = bundle(resume)
    started = []
    sidecar = False
    try:
        for service in (api, sandbox):
            subprocess.run(["docker", "exec", service, "mkdir", target], check=True)
            started.append(service)
            subprocess.run(["docker", "cp", "-", f"{service}:{target}"], input=material, check=True)
        subprocess.run(
            [
                "docker",
                "exec",
                "-d",
                "-w",
                target,
                "-e",
                f"AUDIT_EVAL_SOCKET={socket}",
                sandbox,
                "python",
                "-m",
                "evals.sandbox",
            ],
            check=True,
        )
        sidecar = True
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-w",
                target,
                "-e",
                f"AUDIT_EVAL_SOCKET={socket}",
                "-e",
                f"AUDIT_EVAL_REVISION={revision}",
                *model_environment,
                api,
                "python",
                "-m",
                "evals.runner",
                "--worker",
                *arguments,
            ],
            check=False,
        )
        with tempfile.TemporaryDirectory(prefix="audit-eval-output-") as temp:
            copied = subprocess.run(
                ["docker", "cp", f"{api}:{target}/evals/results/.", temp],
                check=False,
                capture_output=True,
            )
            if copied.returncode == 0:
                results = _ROOT / "evals" / "results"
                results.mkdir(exist_ok=True)
                for path in Path(temp).iterdir():
                    if path.is_file() and (path.name == "summary.md" or path.suffix == ".json"):
                        shutil.copyfile(path, results / path.name)
            elif result.returncode == 0:
                raise RuntimeError("The benchmark completed but the results could not be copied")
        return result.returncode
    finally:
        if sidecar:
            subprocess.run(["docker", "exec", sandbox, "python", "-c", _STOP, target], check=True)
        for service in started:
            subprocess.run(["docker", "exec", service, "python", "-c", _CLEAN, target], check=True)
