"""CLI adapter for task timing and duration estimation."""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from plogger.tasks import CompletedTask, Estimate, TaskError, TaskManager, TaskStatus


DEFAULT_DATA_DIR = Path(".plogger-task-demo")
DEFAULT_RETENTION = 1000
EXIT_CODES = {
    "no_active_task": 4,
    "task_not_found": 4,
    "task_id_required": 3,
}


def _task_type(value: str) -> str:
    task_type = value.strip()
    if not task_type:
        raise argparse.ArgumentTypeError("task type must not be empty")
    return task_type


def _retention(value: str) -> int:
    try:
        retention = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("retention must be a positive integer") from error
    if retention <= 0:
        raise argparse.ArgumentTypeError("retention must be a positive integer")
    return retention


def _status_payload(status: Optional[TaskStatus]) -> dict[str, Any]:
    if status is None:
        return {"active": False}
    return {"active": True, **asdict(status)}


def _completed_payload(completed: CompletedTask) -> dict[str, Any]:
    return {"status": "completed", **asdict(completed)}


def _estimate_payload(estimate: Estimate) -> dict[str, Any]:
    return {**asdict(estimate), "median_seconds": estimate.median_seconds}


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
    if command == "list":
        if not payload["tasks"]:
            return "Активных задач нет."
        lines = ["Активные задачи:"]
        lines.extend(
            f"- «{task['task_type']}»: {_format_duration(task['elapsed_seconds'])} "
            f"(id {task['task_id']})."
            for task in payload["tasks"]
        )
        return "\n".join(lines)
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
        f"Оценка для «{payload['task_type']}»: {_format_duration(payload['estimate_seconds'])} "
        f"(медиана по {payload['sample_count']} записям; максимум "
        f"{_format_duration(payload['max_seconds'])}; {qualifier})."
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Time tasks with unknown duration and estimate future work from PLogger history.",
    )
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    parser.add_argument(
        "--retention",
        type=_retention,
        default=DEFAULT_RETENTION,
        help=f"Keep this many records per task type (default: {DEFAULT_RETENTION}).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    start_parser = subparsers.add_parser("start", help="Start timing a task.")
    start_parser.add_argument("task_type", type=_task_type)

    status_parser = subparsers.add_parser("status", help="Show an active task and elapsed time.")
    status_parser.add_argument("--task-id", help="Select the task by ID.")

    subparsers.add_parser("list", help="List all active tasks.")

    stop_parser = subparsers.add_parser("stop", help="Stop a task and record its duration.")
    stop_parser.add_argument("--task-id", help="Select the task by ID.")

    estimate_parser = subparsers.add_parser("estimate", help="Estimate a task from history.")
    estimate_parser.add_argument("task_type", type=_task_type)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        manager = TaskManager(args.data_dir, retention_limit=args.retention)
        if args.command == "start":
            active = manager.start(args.task_type)
            payload = {"status": "started", "active": True, **asdict(active)}
        elif args.command == "status":
            payload = _status_payload(manager.status(args.task_id))
        elif args.command == "list":
            payload = {"tasks": [asdict(task) for task in manager.list_active()]}
        elif args.command == "stop":
            payload = _completed_payload(manager.stop(args.task_id))
        else:
            payload = _estimate_payload(manager.estimate(args.task_type))
    except TaskError as error:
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
        return EXIT_CODES.get(error.code, 1)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    else:
        print(_render_human(args.command, payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
