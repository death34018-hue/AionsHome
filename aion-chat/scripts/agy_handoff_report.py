#!/usr/bin/env python3
"""Report desktop Antigravity task completion or failure back to AionsHome."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


DEFAULT_ENDPOINT = "http://127.0.0.1:8080"


def submit_report(
    *,
    task_id: str,
    status: str,
    summary: str,
    image: str = "",
    artifact_dir: str = "",
    url: str = "",
    endpoint: str = DEFAULT_ENDPOINT,
    timeout: float = 15.0,
) -> dict:
    base = endpoint.rstrip("/")
    target = f"{base}/api/agy-handoff/tasks/{task_id}/report"
    payload = {
        "status": status,
        "summary": summary,
        "image_path": image,
        "artifact_dir": artifact_dir,
        "url": url,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        target,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw else {"ok": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Send desktop Antigravity handoff report back to AionsHome."
    )
    parser.add_argument("--task-id", required=True, help="Handoff task ID (e.g. agy_...)")
    parser.add_argument(
        "--status",
        choices=("done", "failed"),
        default="done",
        help="Execution result status",
    )
    parser.add_argument("--summary", required=True, help="Concise result summary")
    parser.add_argument("--image", default="", help="Optional absolute path to preview screenshot")
    parser.add_argument("--artifact-dir", default="", help="Optional output folder path")
    parser.add_argument("--url", default="", help="Optional related URL")
    parser.add_argument(
        "--endpoint",
        default=DEFAULT_ENDPOINT,
        help=f"AionsHome base URL (default: {DEFAULT_ENDPOINT})",
    )
    args = parser.parse_args(argv)

    try:
        result = submit_report(
            task_id=args.task_id,
            status=args.status,
            summary=args.summary,
            image=args.image,
            artifact_dir=args.artifact_dir,
            url=args.url,
            endpoint=args.endpoint,
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        print(f"HTTP {exc.code}: {detail}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Report failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
