import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


STEPS = ("restore", "reapply-erasure", "verify-schema", "verify-erasure", "smoke")
MAX_RPO = 15 * 60
MAX_RTO = 4 * 60 * 60


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(UTC)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("timestamp must include a UTC offset") from exc


def atomic_write(path, payload):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        temporary_path = Path(file.name)
        json.dump(payload, file, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    temporary_path.replace(path)


def main():
    parser = argparse.ArgumentParser(description="Verify a recovery in an isolated restore environment")
    parser.add_argument("--environment", required=True, choices=("restore-drill",))
    parser.add_argument("--hooks", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--recovered-at", type=timestamp, required=True)
    parser.add_argument("--failure-at", type=timestamp, required=True)
    parser.add_argument("--started-at", type=timestamp, required=True)
    args = parser.parse_args()
    now = datetime.now(UTC)
    if not args.recovered_at <= args.failure_at <= args.started_at <= now:
        parser.error("expected recovery point, failure, and drill start timestamps in chronological order")

    hooks = [args.hooks.resolve() / step for step in STEPS]
    if any(not hook.is_file() or not os.access(hook, os.X_OK) for hook in hooks):
        parser.error("restore, erasure, schema, and smoke hooks must be executable")

    state = {"environment": args.environment, "steps": {}, "status": "failed", "rpo_seconds": (args.failure_at - args.recovered_at).total_seconds()}
    for hook in hooks:
        try:
            limit = max(1, MAX_RTO - (datetime.now(UTC) - args.started_at).total_seconds())
            subprocess.run([hook], check=True, timeout=limit, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env=os.environ | {"SAFARHUB_ENV": args.environment})
        except (OSError, subprocess.SubprocessError):
            state["steps"][hook.name] = "failed"
            break
        state["steps"][hook.name] = "passed"
    state["rto_seconds"] = (datetime.now(UTC) - args.failure_at).total_seconds()
    if (all(state["steps"].get(step) == "passed" for step in STEPS)
            and state["rpo_seconds"] <= MAX_RPO and state["rto_seconds"] <= MAX_RTO):
        state["status"] = "passed"
    atomic_write(args.output, state)
    return int(state["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
