"""Task lifecycle management and duration estimation from CSV history."""

from __future__ import annotations

import csv
import errno
import io
import json
import math
import os
import statistics
import tempfile
import threading
import time
import uuid
from collections import defaultdict
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .plogger import PLogger


if os.name == "nt":
    import msvcrt
else:
    import fcntl


STATE_VERSION = 2
HISTORY_COLUMNS = [
    "task_id",
    "task_type",
    "started_at",
    "ended_at",
    "duration_seconds",
]
CSV_COLUMNS = ["timestamp", *HISTORY_COLUMNS]
_ACTIVE_FIELDS = {"task_id", "task_type", "started_at", "start_monotonic_ns"}


class TaskError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ActiveTask:
    task_id: str
    task_type: str
    started_at: str
    start_monotonic_ns: int


@dataclass(frozen=True, slots=True)
class TaskStatus:
    task_id: str
    task_type: str
    started_at: str
    elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class CompletedTask:
    task_id: str
    task_type: str
    started_at: str
    ended_at: str
    duration_seconds: float
    recovered: bool


@dataclass(frozen=True, slots=True)
class Estimate:
    task_type: str
    estimate_seconds: float | None
    min_seconds: float | None
    max_seconds: float | None
    mean_seconds: float | None
    p90_seconds: float | None
    stdev_seconds: float | None
    sample_count: int
    status: str

    @property
    def median_seconds(self) -> float | None:
        return self.estimate_seconds


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_REGISTRY_GUARD = threading.Lock()


def _thread_lock(data_dir: Path) -> threading.RLock:
    key = str(data_dir)
    with _LOCKS_REGISTRY_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _task_type(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("task_type must be a string")
    normalized = value.strip()
    if not normalized:
        raise ValueError("task_type must not be empty")
    return normalized


def _parse_utc(value: Any, field: str, code: str) -> datetime:
    if not isinstance(value, str):
        raise TaskError(code, f"Field {field!r} must be an ISO 8601 string.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise TaskError(code, f"Field {field!r} is not valid ISO 8601.") from error
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise TaskError(code, f"Field {field!r} must be UTC.")
    return parsed


def _active_from_record(record: Any, expected_id: str | None = None) -> ActiveTask:
    if not isinstance(record, dict) or set(record) != _ACTIVE_FIELDS:
        raise TaskError("invalid_state", "Active task state has an unexpected shape.")
    task_id = record["task_id"]
    task_type = record["task_type"]
    started_at = record["started_at"]
    start_monotonic_ns = record["start_monotonic_ns"]
    if not isinstance(task_id, str) or not task_id:
        raise TaskError("invalid_state", "Active task is missing a valid task_id.")
    if expected_id is not None and task_id != expected_id:
        raise TaskError("invalid_state", "Active task key does not match its task_id.")
    if not isinstance(task_type, str) or not task_type.strip():
        raise TaskError("invalid_state", "Active task is missing a valid task_type.")
    _parse_utc(started_at, "started_at", "invalid_state")
    if (
        not isinstance(start_monotonic_ns, int)
        or isinstance(start_monotonic_ns, bool)
        or start_monotonic_ns < 0
    ):
        raise TaskError("invalid_state", "Active task has an invalid start_monotonic_ns.")
    return ActiveTask(task_id, task_type, started_at, start_monotonic_ns)


def _active_record(task: ActiveTask) -> dict[str, Any]:
    return {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "started_at": task.started_at,
        "start_monotonic_ns": task.start_monotonic_ns,
    }


def _load_state(path: Path) -> dict[str, ActiveTask]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as state_file:
            state = json.load(state_file)
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise TaskError("invalid_state", f"Cannot read active task state: {error}") from error

    if not isinstance(state, dict):
        raise TaskError("invalid_state", "Active task state must be an object.")
    version = state.get("version")
    if type(version) is not int:
        raise TaskError("invalid_state", "Active task state has an invalid version.")

    if version == STATE_VERSION and set(state) == {"version", "tasks"}:
        records = state["tasks"]
        if not isinstance(records, dict):
            raise TaskError("invalid_state", "Active task collection must be an object.")
        return {
            task_id: _active_from_record(record, expected_id=task_id)
            for task_id, record in records.items()
        }

    if version == 1 and set(state) == {"version", "active"}:
        record = state["active"]
        if record is None:
            return {}
        task = _active_from_record(record)
        return {task.task_id: task}

    raise TaskError("invalid_state", "Unsupported or malformed active task state.")


def _read_history(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    if path.is_dir():
        raise TaskError("storage_error", f"History path is a directory: {path}")
    if path.stat().st_size == 0:
        return []

    try:
        with path.open("r", newline="", encoding="utf-8") as history_file:
            reader = csv.DictReader(history_file)
            if reader.fieldnames != CSV_COLUMNS:
                raise TaskError("invalid_history", "History CSV has an unexpected schema.")
            rows = list(reader)
    except TaskError:
        raise
    except (OSError, UnicodeError, csv.Error) as error:
        raise TaskError("invalid_history", f"Cannot read history CSV: {error}") from error

    task_ids: set[str] = set()
    for line_number, row in enumerate(rows, start=2):
        if set(row) != set(CSV_COLUMNS) or any(value is None for value in row.values()):
            raise TaskError("invalid_history", f"History row {line_number} has the wrong shape.")
        task_id = row["task_id"]
        task_type = row["task_type"]
        if not task_id or not task_type:
            raise TaskError(
                "invalid_history",
                f"History row {line_number} has empty identity fields.",
            )
        if task_id in task_ids:
            raise TaskError("invalid_history", f"Duplicate task_id in history: {task_id}")
        task_ids.add(task_id)

        try:
            datetime.fromisoformat(row["timestamp"])
        except ValueError as error:
            raise TaskError(
                "invalid_history",
                f"History row {line_number} has an invalid timestamp.",
            ) from error
        for field in ("started_at", "ended_at"):
            _parse_utc(row[field], field, "invalid_history")

        try:
            duration = float(row["duration_seconds"])
        except ValueError as error:
            raise TaskError(
                "invalid_history",
                f"History row {line_number} has a nonnumeric duration.",
            ) from error
        if not math.isfinite(duration) or duration < 0:
            raise TaskError(
                "invalid_history",
                f"History row {line_number} has an invalid duration.",
            )

    return rows


def _remove_temporary(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink()
        except OSError:
            pass


def _atomic_write_state(path: Path, tasks: dict[str, ActiveTask]) -> None:
    payload = json.dumps(
        {
            "version": STATE_VERSION,
            "tasks": {
                task_id: _active_record(tasks[task_id]) for task_id in sorted(tasks)
            },
        },
        ensure_ascii=False,
        allow_nan=False,
    )
    descriptor: int | None = None
    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}-",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
            descriptor = None
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, path)
    except OSError as error:
        raise TaskError("storage_error", f"Cannot save active task state: {error}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        _remove_temporary(temporary_path)


def _atomic_write_history(path: Path, rows: list[dict[str, str]]) -> None:
    descriptor: int | None = None
    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}-",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as temporary_file:
            descriptor = None
            writer = csv.DictWriter(temporary_file, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, path)
    except OSError as error:
        raise TaskError("storage_error", f"Cannot save history CSV: {error}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        _remove_temporary(temporary_path)


def _apply_retention(
    rows: list[dict[str, str]],
    retention_limit: int | None,
) -> list[dict[str, str]]:
    if retention_limit is None:
        return rows
    seen: dict[str, int] = defaultdict(int)
    kept_reversed: list[dict[str, str]] = []
    for row in reversed(rows):
        task_type = row["task_type"]
        if seen[task_type] < retention_limit:
            kept_reversed.append(row)
            seen[task_type] += 1
    kept_reversed.reverse()
    return kept_reversed


def _is_lock_contention(error: OSError) -> bool:
    return (
        getattr(error, "winerror", None) in {13, 33}
        or error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
    )


@contextmanager
def _file_lock(path: Path, timeout: float) -> Iterator[None]:
    try:
        lock_file = path.open("a+b")
    except OSError as error:
        raise TaskError("storage_error", f"Cannot open task lock: {error}") from error

    try:
        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
            os.fsync(lock_file.fileno())
    except OSError as error:
        lock_file.close()
        raise TaskError("storage_error", f"Cannot initialize task lock: {error}") from error

    acquired = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                lock_file.seek(0)
                if os.name == "nt":
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as error:
                if not _is_lock_contention(error):
                    raise TaskError("storage_error", f"Cannot lock task directory: {error}") from error
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TaskError("lock_timeout", "Timed out waiting for the task directory lock.")
                time.sleep(min(0.02, remaining))

        yield
    finally:
        if acquired:
            try:
                lock_file.seek(0)
                if os.name == "nt":
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        lock_file.close()


def _elapsed_seconds(task: ActiveTask) -> float:
    elapsed = (time.monotonic_ns() - task.start_monotonic_ns) / 1_000_000_000
    if elapsed < 0:
        raise TaskError("clock_error", "Monotonic clock moved backwards.")
    return elapsed


def _status(task: ActiveTask) -> TaskStatus:
    return TaskStatus(
        task_id=task.task_id,
        task_type=task.task_type,
        started_at=task.started_at,
        elapsed_seconds=_elapsed_seconds(task),
    )


class TaskManager:
    """Manage active tasks and estimate durations from per-type CSV history."""

    def __init__(
        self,
        data_dir: str | Path,
        retention_limit: int | None = 1000,
        lock_timeout: float = 10.0,
    ):
        if retention_limit is not None and (
            isinstance(retention_limit, bool)
            or not isinstance(retention_limit, int)
            or retention_limit <= 0
        ):
            raise ValueError("retention_limit must be a positive integer or None")
        if (
            isinstance(lock_timeout, bool)
            or not isinstance(lock_timeout, (int, float))
            or not math.isfinite(lock_timeout)
            or lock_timeout < 0
        ):
            raise ValueError("lock_timeout must be a finite nonnegative number")
        try:
            self.data_dir = Path(data_dir).expanduser().resolve(strict=False)
        except (OSError, RuntimeError) as error:
            raise TaskError("storage_error", f"Cannot resolve data directory: {error}") from error
        self.retention_limit = retention_limit
        self.lock_timeout = float(lock_timeout)

    def _directory_exists(self) -> bool:
        try:
            if not self.data_dir.exists():
                return False
            if not self.data_dir.is_dir():
                raise TaskError("storage_error", f"Data path is not a directory: {self.data_dir}")
            return True
        except OSError as error:
            raise TaskError("storage_error", f"Cannot inspect data directory: {error}") from error

    @contextmanager
    def _locked(self, write: bool = False) -> Iterator[bool]:
        exists = self._directory_exists()
        if write and not exists:
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise TaskError("storage_error", f"Cannot create data directory: {error}") from error
            exists = True
        if not write and not exists:
            yield False
            return
        with _thread_lock(self.data_dir):
            with _file_lock(self.data_dir / ".tasks.lock", self.lock_timeout):
                yield True

    def _select_task(
        self,
        tasks: dict[str, ActiveTask],
        task_id: str | None,
    ) -> ActiveTask:
        if task_id is not None:
            try:
                return tasks[task_id]
            except (KeyError, TypeError):
                raise TaskError("task_not_found", f"Active task not found: {task_id}") from None
        if not tasks:
            raise TaskError("no_active_task", "No active task.")
        if len(tasks) > 1:
            raise TaskError("task_id_required", "task_id is required when multiple tasks are active.")
        return next(iter(tasks.values()))

    def start(self, task_type: str) -> ActiveTask:
        task_type = _task_type(task_type)
        with self._locked(write=True):
            tasks = _load_state(self.data_dir / "active.json")
            task = ActiveTask(
                task_id=uuid.uuid4().hex,
                task_type=task_type,
                started_at=datetime.now(timezone.utc).isoformat(),
                start_monotonic_ns=time.monotonic_ns(),
            )
            tasks[task.task_id] = task
            _atomic_write_state(self.data_dir / "active.json", tasks)
            return task

    def status(self, task_id: str | None = None) -> TaskStatus | None:
        with self._locked() as locked:
            if not locked:
                if task_id is not None:
                    raise TaskError("task_not_found", f"Active task not found: {task_id}")
                return None
            tasks = _load_state(self.data_dir / "active.json")
            if task_id is None and not tasks:
                return None
            return _status(self._select_task(tasks, task_id))

    def list_active(self) -> tuple[TaskStatus, ...]:
        with self._locked() as locked:
            if not locked:
                return ()
            tasks = _load_state(self.data_dir / "active.json")
            return tuple(
                _status(tasks[task_id]) for task_id in sorted(tasks, key=lambda key: (tasks[key].started_at, key))
            )

    def cancel(self, task_id: str) -> None:
        if not self._directory_exists():
            raise TaskError("task_not_found", f"Active task not found: {task_id}")
        with self._locked(write=True):
            tasks = _load_state(self.data_dir / "active.json")
            try:
                del tasks[task_id]
            except (KeyError, TypeError):
                raise TaskError("task_not_found", f"Active task not found: {task_id}") from None
            _atomic_write_state(self.data_dir / "active.json", tasks)

    def stop(self, task_id: str | None = None) -> CompletedTask:
        if not self._directory_exists():
            raise TaskError("no_active_task", "No active task.")
        with self._locked(write=True):
            state_path = self.data_dir / "active.json"
            history_path = self.data_dir / "history.csv"
            tasks = _load_state(state_path)
            task = self._select_task(tasks, task_id)
            previous_rows = _read_history(history_path)

            for row in previous_rows:
                if row["task_id"] == task.task_id:
                    if row["task_type"] != task.task_type or row["started_at"] != task.started_at:
                        raise TaskError(
                            "invalid_history",
                            "Active task conflicts with an existing history record.",
                        )
                    del tasks[task.task_id]
                    _atomic_write_state(state_path, tasks)
                    return CompletedTask(
                        task_id=row["task_id"],
                        task_type=row["task_type"],
                        started_at=row["started_at"],
                        ended_at=row["ended_at"],
                        duration_seconds=float(row["duration_seconds"]),
                        recovered=True,
                    )

            ended_at = datetime.now(timezone.utc).isoformat()
            duration_text = f"{_elapsed_seconds(task):.6f}"
            record = {
                "task_id": task.task_id,
                "task_type": task.task_type,
                "started_at": task.started_at,
                "ended_at": ended_at,
                "duration_seconds": duration_text,
            }
            written_row = self._stage_append(previous_rows, record)
            expected_rows = _apply_retention(
                [*previous_rows, written_row],
                self.retention_limit,
            )
            _atomic_write_history(history_path, expected_rows)
            try:
                durable_rows = _read_history(history_path)
            except TaskError as error:
                raise TaskError(
                    "history_write_failed",
                    f"Cannot verify durable history write: {error.message}",
                ) from error
            if durable_rows != expected_rows:
                raise TaskError("history_write_failed", "Durable history does not match the completed task.")

            del tasks[task.task_id]
            _atomic_write_state(state_path, tasks)
            return CompletedTask(
                task_id=task.task_id,
                task_type=task.task_type,
                started_at=task.started_at,
                ended_at=ended_at,
                duration_seconds=float(duration_text),
                recovered=False,
            )

    def _stage_append(
        self,
        previous_rows: list[dict[str, str]],
        record: dict[str, str],
    ) -> dict[str, str]:
        descriptor: int | None = None
        temporary_path: Path | None = None
        diagnostic = io.StringIO()
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                dir=self.data_dir,
                prefix=".history-stage-",
                suffix=".csv",
            )
            temporary_path = Path(temporary_name)
            with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as staging_file:
                descriptor = None
                writer = csv.DictWriter(staging_file, fieldnames=CSV_COLUMNS)
                writer.writeheader()
                writer.writerows(previous_rows)
            with redirect_stdout(diagnostic):
                logger = PLogger(
                    log_path=temporary_path,
                    header=HISTORY_COLUMNS,
                    max_entries=0,
                    rotation_strategy="fifo",
                )
                logger.log(record)
            rows = _read_history(temporary_path)
        except TaskError as error:
            raise TaskError(
                "history_write_failed",
                diagnostic.getvalue().strip() or error.message,
            ) from error
        except Exception as error:
            raise TaskError(
                "history_write_failed",
                diagnostic.getvalue().strip() or f"Cannot stage history append: {error}",
            ) from error
        finally:
            if descriptor is not None:
                os.close(descriptor)
            _remove_temporary(temporary_path)

        if len(rows) != len(previous_rows) + 1 or rows[:-1] != previous_rows:
            message = diagnostic.getvalue().strip() or "History row count changed unexpectedly."
            raise TaskError("history_write_failed", message)
        written = rows[-1]
        if any(written[column] != value for column, value in record.items()):
            raise TaskError("history_write_failed", "Written history row does not match the completed task.")
        return written

    def estimate(self, task_type: str) -> Estimate:
        task_type = _task_type(task_type)
        with self._locked() as locked:
            rows = _read_history(self.data_dir / "history.csv") if locked else []
        durations = [
            float(row["duration_seconds"]) for row in rows if row["task_type"] == task_type
        ]
        sample_count = len(durations)
        if sample_count == 0:
            return Estimate(
                task_type=task_type,
                estimate_seconds=None,
                min_seconds=None,
                max_seconds=None,
                mean_seconds=None,
                p90_seconds=None,
                stdev_seconds=None,
                sample_count=0,
                status="no_data",
            )

        ordered = sorted(durations)
        return Estimate(
            task_type=task_type,
            estimate_seconds=statistics.median(ordered),
            min_seconds=ordered[0],
            max_seconds=ordered[-1],
            mean_seconds=statistics.fmean(ordered),
            p90_seconds=ordered[math.ceil(0.9 * sample_count) - 1],
            stdev_seconds=statistics.stdev(ordered) if sample_count >= 2 else None,
            sample_count=sample_count,
            status="preliminary" if sample_count < 3 else "ready",
        )

    @contextmanager
    def timing(self, task_type: str) -> Iterator[ActiveTask]:
        task = self.start(task_type)
        try:
            yield task
        except BaseException:
            try:
                self.cancel(task.task_id)
            except TaskError:
                pass
            raise
        else:
            self.stop(task.task_id)


__all__ = [
    "ActiveTask",
    "CompletedTask",
    "Estimate",
    "TaskError",
    "TaskManager",
    "TaskStatus",
]
