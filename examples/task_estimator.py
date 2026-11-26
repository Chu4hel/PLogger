"""Demo CLI for timing tasks and estimating future work from PLogger history."""

import argparse
import csv
import io
import json
import math
import os
import statistics
import sys
import tempfile
import time
import uuid
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from plogger import PLogger


DEFAULT_DATA_DIR = Path(".plogger-task-demo")
STATE_VERSION = 1
HISTORY_COLUMNS = [
    "task_id",
    "task_type",
    "started_at",
    "ended_at",
    "duration_seconds",
]
CSV_COLUMNS = ["timestamp", *HISTORY_COLUMNS]


class DemoError(Exception):
    def __init__(self, code: str, message: str, exit_code: int = 1):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


def _task_type(value: str) -> str:
    task_type = value.strip()
    if not task_type:
        raise argparse.ArgumentTypeError("task type must not be empty")
    return task_type


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise DemoError("invalid_state", f"Active task field {field!r} must be a string.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise DemoError("invalid_state", f"Active task field {field!r} is not ISO 8601.") from error
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise DemoError("invalid_state", f"Active task field {field!r} must be UTC.")
    return parsed


def _validate_data_dir(data_dir: Path) -> None:
    if data_dir.exists() and not data_dir.is_dir():
        raise DemoError("storage_error", f"Data path is not a directory: {data_dir}")


def _load_active(data_dir: Path) -> Optional[dict[str, Any]]:
    _validate_data_dir(data_dir)
    state_path = data_dir / "active.json"
    if not state_path.exists():
        return None

    try:
        with state_path.open("r", encoding="utf-8") as state_file:
            state = json.load(state_file)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise DemoError("invalid_state", f"Cannot read active task state: {error}") from error

    if not isinstance(state, dict) or state.get("version") != STATE_VERSION:
        raise DemoError("invalid_state", "Unsupported or malformed active task state.")
    active = state.get("active")
    if active is None:
        return None
    if not isinstance(active, dict):
        raise DemoError("invalid_state", "Active task state must be an object or null.")

    task_id = active.get("task_id")
    task_type = active.get("task_type")
    started_at = active.get("started_at")
    start_monotonic_ns = active.get("start_monotonic_ns")
    if not isinstance(task_id, str) or not task_id:
        raise DemoError("invalid_state", "Active task is missing a valid task_id.")
    if not isinstance(task_type, str) or not task_type:
        raise DemoError("invalid_state", "Active task is missing a valid task_type.")
    _parse_utc(started_at, "started_at")
    if (
        not isinstance(start_monotonic_ns, int)
        or isinstance(start_monotonic_ns, bool)
        or start_monotonic_ns < 0
    ):
        raise DemoError("invalid_state", "Active task has an invalid start_monotonic_ns.")

    return {
        "task_id": task_id,
        "task_type": task_type,
        "started_at": started_at,
        "start_monotonic_ns": start_monotonic_ns,
    }


def _save_state(data_dir: Path, active: Optional[dict[str, Any]]) -> None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise DemoError("storage_error", f"Cannot create data directory: {error}") from error

    state_path = data_dir / "active.json"
    payload = json.dumps(
        {"version": STATE_VERSION, "active": active},
        ensure_ascii=False,
        allow_nan=False,
    )
    descriptor, temporary_name = tempfile.mkstemp(
        dir=data_dir,
        prefix=".active-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_name, state_path)
    except OSError as error:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise DemoError("storage_error", f"Cannot save active task state: {error}") from error


def _read_history(data_dir: Path) -> list[dict[str, str]]:
    _validate_data_dir(data_dir)
    history_path = data_dir / "history.csv"
    if not history_path.exists():
        return []
    if history_path.is_dir():
        raise DemoError("storage_error", f"History path is a directory: {history_path}")
    if history_path.stat().st_size == 0:
        return []

    try:
        with history_path.open("r", newline="", encoding="utf-8") as history_file:
            reader = csv.DictReader(history_file)
            if reader.fieldnames != CSV_COLUMNS:
                raise DemoError("invalid_history", "History CSV has an unexpected schema.")
            rows = list(reader)
    except DemoError:
        raise
    except (OSError, UnicodeError, csv.Error) as error:
        raise DemoError("invalid_history", f"Cannot read history CSV: {error}") from error

    task_ids: set[str] = set()
    for line_number, row in enumerate(rows, start=2):
        if None in row or any(value is None for value in row.values()):
            raise DemoError("invalid_history", f"History row {line_number} has the wrong shape.")
        task_id = row["task_id"]
        task_type = row["task_type"]
        if not task_id or not task_type:
            raise DemoError("invalid_history", f"History row {line_number} has empty identity fields.")
        if task_id in task_ids:
            raise DemoError("invalid_history", f"Duplicate task_id in history: {task_id}")
        task_ids.add(task_id)

        for field in ("timestamp", "started_at", "ended_at"):
            try:
                datetime.fromisoformat(row[field])
            except ValueError as error:
                raise DemoError(
                    "invalid_history",
                    f"History row {line_number} has an invalid {field}.",
                ) from error
        for field in ("started_at", "ended_at"):
            parsed = datetime.fromisoformat(row[field])
            if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
                raise DemoError(
                    "invalid_history",
                    f"History row {line_number} field {field} must be UTC.",
                )

        try:
            duration = float(row["duration_seconds"])
        except ValueError as error:
            raise DemoError(
                "invalid_history",
                f"History row {line_number} has a nonnumeric duration.",
            ) from error
        if not math.isfinite(duration) or duration < 0:
            raise DemoError(
                "invalid_history",
                f"History row {line_number} has an invalid duration.",
            )

    return rows


def _estimate(data_dir: Path, task_type: str) -> dict[str, Any]:
    durations = [
        float(row["duration_seconds"])
        for row in _read_history(data_dir)
        if row["task_type"] == task_type
    ]
    sample_count = len(durations)
    if sample_count == 0:
        status = "no_data"
        estimate_seconds = None
    else:
        status = "preliminary" if sample_count < 3 else "ready"
        estimate_seconds = statistics.median(durations)
    return {
        "task_type": task_type,
        "estimate_seconds": estimate_seconds,
        "sample_count": sample_count,
        "status": status,
    }


def _start(data_dir: Path, task_type: str) -> dict[str, Any]:
    if _load_active(data_dir) is not None:
        raise DemoError(
            "task_already_active",
            "A task is already active in this data directory.",
            exit_code=3,
        )
    active = {
        "task_id": uuid.uuid4().hex,
        "task_type": task_type,
        "started_at": _utc_now().isoformat(),
        "start_monotonic_ns": time.monotonic_ns(),
    }
    _save_state(data_dir, active)
    return {"status": "started", "active": True, **active}


def _status(data_dir: Path) -> dict[str, Any]:
    active = _load_active(data_dir)
    if active is None:
        return {"active": False}
    elapsed_seconds = (time.monotonic_ns() - active["start_monotonic_ns"]) / 1_000_000_000
    if elapsed_seconds < 0:
        raise DemoError("clock_error", "Monotonic clock moved backwards.")
    return {"active": True, **active, "elapsed_seconds": elapsed_seconds}


def _clear_active(data_dir: Path) -> None:
    _save_state(data_dir, None)


def _recover_completed(
    data_dir: Path,
    active: dict[str, Any],
    rows: list[dict[str, str]],
) -> Optional[dict[str, Any]]:
    matches = [row for row in rows if row["task_id"] == active["task_id"]]
    if not matches:
        return None
    row = matches[0]
    if row["task_type"] != active["task_type"] or row["started_at"] != active["started_at"]:
        raise DemoError("invalid_history", "Active task conflicts with an existing history record.")
    _clear_active(data_dir)
    return {
        "status": "completed",
        "recovered": True,
        "task_id": row["task_id"],
        "task_type": row["task_type"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "duration_seconds": float(row["duration_seconds"]),
    }


def _stop(data_dir: Path) -> dict[str, Any]:
    active = _load_active(data_dir)
    if active is None:
        raise DemoError("no_active_task", "No task is active.", exit_code=4)

    previous_rows = _read_history(data_dir)
    recovered = _recover_completed(data_dir, active, previous_rows)
    if recovered is not None:
        return recovered

    ended_at = _utc_now().isoformat()
    duration_seconds = (time.monotonic_ns() - active["start_monotonic_ns"]) / 1_000_000_000
    if duration_seconds < 0:
        raise DemoError("clock_error", "Monotonic clock moved backwards.")
    duration_text = f"{duration_seconds:.6f}"
    record = {
        "task_id": active["task_id"],
        "task_type": active["task_type"],
        "started_at": active["started_at"],
        "ended_at": ended_at,
        "duration_seconds": duration_text,
    }

    diagnostic = io.StringIO()
    try:
        logger = PLogger(
            log_path=data_dir / "history.csv",
            header=HISTORY_COLUMNS,
            max_entries=0,
            rotation_strategy="fifo",
        )
        with redirect_stdout(diagnostic):
            logger.log(record)
    except Exception as error:
        raise DemoError("history_write_failed", f"Cannot write history: {error}") from error

    try:
        rows = _read_history(data_dir)
    except DemoError as error:
        raise DemoError("history_write_failed", f"Cannot verify history write: {error.message}") from error

    if len(rows) != len(previous_rows) + 1 or rows[: len(previous_rows)] != previous_rows:
        message = diagnostic.getvalue().strip() or "History row count changed unexpectedly."
        raise DemoError("history_write_failed", message)
    written = rows[-1]
    if any(written[column] != value for column, value in record.items()):
        raise DemoError("history_write_failed", "Written history row does not match the completed task.")

    _clear_active(data_dir)
    return {
        "status": "completed",
        "recovered": False,
        "task_id": active["task_id"],
        "task_type": active["task_type"],
        "started_at": active["started_at"],
        "ended_at": ended_at,
        "duration_seconds": float(duration_text),
    }


def _format_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "нет данных"
    total_seconds = max(0, round(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours} ч {minutes} мин {seconds} с"
    if minutes:
        return f"{minutes} мин {seconds} с"
    return f"{seconds} с"


def _render_human(command: str, payload: dict[str, Any]) -> str:
    if command == "start":
        return f"Задача «{payload['task_type']}» запущена (id {payload['task_id']})."
    if command == "status":
        if not payload["active"]:
            return "Активной задачи нет."
        return (
            f"Активная задача «{payload['task_type']}»: "
            f"{_format_duration(payload['elapsed_seconds'])}."
        )
    if command == "stop":
        suffix = " Восстановлено после ранее сохранённого завершения." if payload["recovered"] else ""
        return (
            f"Задача «{payload['task_type']}» завершена: "
            f"{_format_duration(payload['duration_seconds'])}.{suffix}"
        )
    if payload["status"] == "no_data":
        return f"Оценки для «{payload['task_type']}» пока нет (0 завершённых задач)."
    qualifier = "предварительно" if payload["status"] == "preliminary" else "готово"
    return (
        f"Оценка для «{payload['task_type']}»: "
        f"{_format_duration(payload['estimate_seconds'])} "
        f"(медиана по {payload['sample_count']} записям; {qualifier})."
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Time tasks with unknown duration and estimate future work from PLogger history.",
    )
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    start_parser = subparsers.add_parser("start", help="Start timing a task.")
    start_parser.add_argument("task_type", type=_task_type)

    subparsers.add_parser("status", help="Show the active task and elapsed time.")
    subparsers.add_parser("stop", help="Stop the active task and record its duration.")

    estimate_parser = subparsers.add_parser("estimate", help="Estimate a task from history.")
    estimate_parser.add_argument("task_type", type=_task_type)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "start":
            payload = _start(args.data_dir, args.task_type)
        elif args.command == "status":
            payload = _status(args.data_dir)
        elif args.command == "stop":
            payload = _stop(args.data_dir)
        else:
            payload = _estimate(args.data_dir, args.task_type)
    except DemoError as error:
        if args.json:
            print(
                json.dumps(
                    {"error": {"code": error.code, "message": error.message}},
                    ensure_ascii=False,
                    allow_nan=False,
                ),
                file=sys.stderr,
            )
        else:
            print(f"Ошибка: {error.message}", file=sys.stderr)
        return error.exit_code

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    else:
        print(_render_human(args.command, payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
