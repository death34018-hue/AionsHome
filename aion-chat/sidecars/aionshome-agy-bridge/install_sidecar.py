#!/usr/bin/env python3
"""Install the AionsHome -> Desktop Antigravity bridge sidecar into ~/.gemini/config/sidecars."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


SIDECAR_DIR = Path(__file__).resolve().parent
REPO_ROOT = SIDECAR_DIR.parents[2]
SURPRISES_RULES_TEMPLATE = SIDECAR_DIR / "surprises_GEMINI.md"
DEFAULT_TARGET_DIR = Path.home() / ".gemini" / "config" / "sidecars" / "aionshome-agy-bridge"
DEFAULT_ENDPOINT = "http://127.0.0.1:8080"


def detect_python_executable(repo_root: Path) -> Path:
    """Prefer the repository's virtualenv python, falling back to the current interpreter."""
    candidates = [
        repo_root / ".venv" / "Scripts" / "python.exe",
        repo_root / ".venv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return Path(sys.executable).resolve()


def build_sidecar_config(
    *,
    python_exe: Path,
    bridge_daemon_path: Path,
    surprises_dir: Path,
    report_script_path: Path,
    endpoint: str = DEFAULT_ENDPOINT,
) -> dict:
    """Render sidecar.json from sidecar.example.json using resolved local paths."""
    template_path = SIDECAR_DIR / "sidecar.example.json"
    cfg = json.loads(template_path.read_text(encoding="utf-8"))

    resolved_python = Path(python_exe).resolve() if os.path.isabs(str(python_exe)) else Path(python_exe)
    resolved_daemon = bridge_daemon_path.resolve()
    resolved_surprises = surprises_dir.resolve()
    resolved_report = report_script_path.resolve()

    args = ["-u", str(resolved_daemon), "--surprises-root", str(resolved_surprises)]
    clean_endpoint = (endpoint or "").strip().rstrip("/")
    if clean_endpoint and clean_endpoint != DEFAULT_ENDPOINT:
        args.extend(["--endpoint", clean_endpoint])

    cfg["command"] = str(resolved_python)
    cfg["args"] = args
    cfg["agent_permissions"] = {
        "workspace_uris": [resolved_surprises.as_uri()],
        "access_grants": [
            f"read_file({resolved_surprises.as_posix()})",
            f"write_file({resolved_surprises.as_posix()})",
            f"command({resolved_python} -u {resolved_report})",
        ],
    }
    return cfg


def sync_surprises_rules(
    surprises_dir: Path,
    *,
    template_path: Path | None = None,
) -> Path | None:
    """Sync the surprises workspace GEMINI.md rules from the tracked template."""
    src = (template_path or SURPRISES_RULES_TEMPLATE).resolve()
    if not src.is_file():
        return None
    target_dir = Path(surprises_dir).expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / "GEMINI.md"
    content = src.read_text(encoding="utf-8")
    if not dest.is_file() or dest.read_text(encoding="utf-8", errors="replace") != content:
        dest.write_text(content, encoding="utf-8")
    return dest


def install_sidecar(
    *,
    repo_root: Path | None = None,
    target_dir: Path | None = None,
    python_exe: Path | None = None,
    endpoint: str = DEFAULT_ENDPOINT,
    dry_run: bool = False,
) -> dict:
    """Copy bridge_daemon.py and write sidecar.json for the current machine."""
    effective_repo = (repo_root or REPO_ROOT).expanduser().resolve()
    effective_target = (target_dir or DEFAULT_TARGET_DIR).expanduser().resolve()
    effective_python = (
        Path(python_exe).expanduser().resolve()
        if python_exe is not None
        else detect_python_executable(effective_repo)
    )

    surprises_dir = (effective_repo / "surprises").resolve()
    surprises_rules_path = surprises_dir / "GEMINI.md"
    report_script_path = (effective_repo / "aion-chat" / "scripts" / "agy_handoff_report.py").resolve()
    installed_daemon = effective_target / "bridge_daemon.py"
    installed_cfg = effective_target / "sidecar.json"

    cfg = build_sidecar_config(
        python_exe=effective_python,
        bridge_daemon_path=installed_daemon,
        surprises_dir=surprises_dir,
        report_script_path=report_script_path,
        endpoint=endpoint,
    )

    if not dry_run:
        surprises_dir.mkdir(parents=True, exist_ok=True)
        sync_surprises_rules(surprises_dir)
        effective_target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SIDECAR_DIR / "bridge_daemon.py", installed_daemon)
        installed_cfg.write_text(
            json.dumps(cfg, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return {
        "target_dir": effective_target,
        "bridge_daemon_path": installed_daemon,
        "sidecar_json_path": installed_cfg,
        "surprises_dir": surprises_dir,
        "surprises_rules_path": surprises_rules_path,
        "config": cfg,
        "dry_run": dry_run,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install AionsHome Antigravity desktop bridge sidecar."
    )
    parser.add_argument("--target-dir", default="", help="Target sidecar directory")
    parser.add_argument("--repo-root", default="", help="Path to AionsHome repository root")
    parser.add_argument("--python", dest="python_exe", default="", help="Python executable path")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help="AionsHome base URL")
    parser.add_argument("--dry-run", action="store_true", help="Print rendered config without writing files")
    parser.add_argument("--check", action="store_true", help="Check whether agentapi is reachable")
    args = parser.parse_args(argv)

    result = install_sidecar(
        repo_root=Path(args.repo_root) if args.repo_root else None,
        target_dir=Path(args.target_dir) if args.target_dir else None,
        python_exe=Path(args.python_exe) if args.python_exe else None,
        endpoint=args.endpoint,
        dry_run=args.dry_run,
    )

    if args.dry_run:
        print(json.dumps(result["config"], indent=2, ensure_ascii=False))
    else:
        print(f"Installed bridge_daemon.py -> {result['bridge_daemon_path']}")
        print(f"Written sidecar.json      -> {result['sidecar_json_path']}")
        print(f"Surprises workspace       -> {result['surprises_dir']}")
        print(f"Synced surprises rules    -> {result['surprises_rules_path']}")

    if args.check:
        daemon_to_check = (
            SIDECAR_DIR / "bridge_daemon.py"
            if args.dry_run
            else result["bridge_daemon_path"]
        )
        proc = subprocess.run(
            [result["config"]["command"], str(daemon_to_check), "--check-agentapi"],
            check=False,
        )
        if proc.returncode != 0:
            return proc.returncode

    if not args.dry_run:
        print("Next: restart or reload Desktop Antigravity so it picks up the sidecar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
