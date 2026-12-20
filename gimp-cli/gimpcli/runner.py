"""Find GIMP and run generated Script-Fu in one headless session."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

from .scheme import Job, job_block

CANDIDATES = ("gimp-console-2.10", "gimp-console", "gimp-2.10", "gimp")


class GimpNotFound(RuntimeError):
    pass


def find_gimp(explicit: str | None = None) -> str:
    """Return the GIMP binary: --gimp, then $GIMP_BIN, then the usual names."""
    for cand in (explicit, os.environ.get("GIMP_BIN"), *CANDIDATES):
        if not cand:
            continue
        path = shutil.which(cand) or (cand if os.path.isfile(cand) else None)
        if path:
            return path
    raise GimpNotFound(
        "GIMP not found. Install GIMP 2.10 (e.g. `apt install gimp`) "
        "or point --gimp / $GIMP_BIN at gimp-console."
    )


def gimp_version(binary: str) -> str:
    out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60)
    return out.stdout.strip()


@dataclass
class RunResult:
    results: list[dict]
    returncode: int
    log: str


def run_script(binary: str, blocks: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    cmd = [binary, "-i", "-n", "-d", "-f", "--batch-interpreter", "plug-in-script-fu-eval"]
    for b in blocks:
        cmd += ["-b", b]
    cmd += ["-b", "(gimp-quit 0)"]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def run_jobs(binary: str, jobs: list[Job], timeout: float | None = None) -> RunResult:
    """Process all jobs in one GIMP launch and return one result dict per job."""
    with tempfile.TemporaryDirectory(prefix="gimpcli-") as tmp:
        status = {j.index: os.path.join(tmp, f"{j.index}.json") for j in jobs}
        blocks = [job_block(j, status[j.index]) for j in jobs]
        proc = run_script(binary, blocks, timeout=timeout)
        log = (proc.stdout + proc.stderr).strip()
        results = []
        for j in jobs:
            entry: dict = {"input": j.src, "output": j.dst}
            try:
                with open(status[j.index], encoding="utf-8") as fh:
                    entry.update(json.loads(fh.readline()))
            except (OSError, json.JSONDecodeError):
                entry.update({"index": j.index, "ok": False, "step": "unknown"})
            entry.pop("index", None)
            if not entry["ok"]:
                entry["error"] = _error_for(j, entry.get("step"), log)
            results.append(entry)
        return RunResult(results=results, returncode=proc.returncode, log=log)


def _error_for(job: Job, step: str | None, log: str) -> str:
    """Best-effort error text: GIMP's messages that mention this file, else the step."""
    lines = [ln for ln in log.splitlines() if "Error" in ln or "error" in ln]
    for i, ln in enumerate(log.splitlines()):
        if job.src in ln or (job.dst and job.dst in ln):
            return ln.strip()
    msg = f"failed at step '{step}'"
    if lines:
        msg += f" ({lines[-1].strip()})"
    return msg
