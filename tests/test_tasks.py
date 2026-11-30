import csv
import json
import math
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

import plogger.tasks as task_module
from plogger import PLogger
from plogger.tasks import CSV_COLUMNS, TaskError, TaskManager


def read_state(data_dir: Path) -> dict[str, Any]:
    return json.loads((data_dir / "active.json").read_text(encoding="utf-8"))


def write_state(data_dir: Path, state: dict[str, Any]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "active.json").write_text(json.dumps(state), encoding="utf-8")


def read_history(data_dir: Path) -> list[dict[str, str]]:
    path = data_dir / "history.csv"
    if not path.exists():
        return []
    with path.open("r", newline="", encoding="utf-8") as history_file:
        return list(csv.DictReader(history_file))


def make_history_row(
    task_id: str,
    task_type: str,
    duration: float,
    started_at: Optional[datetime] = None,
) -> dict[str, str]:
    started_at = started_at or datetime.now(timezone.utc)
    return {
        "timestamp": datetime.now().isoformat(),
        "task_id": task_id,
        "task_type": task_type,
        "started_at": started_at.isoformat(),
        "ended_at": (started_at + timedelta(seconds=duration)).isoformat(),
        "duration_seconds": str(duration),
    }


def write_history(
    data_dir: Path,
    rows: list[dict[str, str]],
    columns: Optional[list[str]] = None,
) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "history.csv").open("w", newline="", encoding="utf-8") as history_file:
        writer = csv.DictWriter(history_file, fieldnames=columns or CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def set_elapsed(data_dir: Path, task_id: str, seconds: float) -> None:
    state = read_state(data_dir)
    state["tasks"][task_id]["start_monotonic_ns"] = (
        time.monotonic_ns() - round(seconds * 1_000_000_000)
    )
    write_state(data_dir, state)


def complete_task(manager: TaskManager, task_type: str, seconds: float):
    active = manager.start(task_type)
    set_elapsed(manager.data_dir, active.task_id, seconds)
    completed = manager.stop(active.task_id)
    assert completed.duration_seconds == pytest.approx(seconds, abs=0.1)
    return completed


def test_read_only_calls_do_not_create_missing_directory(tmp_path: Path):
    data_dir = tmp_path / "missing"
    manager = TaskManager(data_dir)

    assert manager.status() is None
    assert manager.list_active() == ()
    assert manager.estimate("build").status == "no_data"
    assert not data_dir.exists()


def test_multiple_tasks_lifecycle(tmp_path: Path):
    manager = TaskManager(tmp_path)
    first = manager.start("build")
    second = manager.start("review")

    assert len(read_state(tmp_path)["tasks"]) == 2
    assert manager.status(first.task_id).task_type == "build"
    assert {task.task_id for task in manager.list_active()} == {first.task_id, second.task_id}
    with pytest.raises(TaskError) as error:
        manager.status()
    assert error.value.code == "task_id_required"
    with pytest.raises(TaskError) as error:
        manager.status("missing")
    assert error.value.code == "task_not_found"

    state_before = (tmp_path / "active.json").read_bytes()
    with pytest.raises(TaskError) as error:
        manager.stop()
    assert error.value.code == "task_id_required"
    assert (tmp_path / "active.json").read_bytes() == state_before

    assert manager.stop(first.task_id).recovered is False
    assert manager.stop(second.task_id).task_type == "review"
    assert manager.status() is None
    assert manager.list_active() == ()
    assert len(read_history(tmp_path)) == 2
    assert (tmp_path / ".tasks.lock").exists()


def test_cancel_removes_task_without_history(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")

    manager.cancel(active.task_id)

    assert manager.status() is None
    assert not (tmp_path / "history.csv").exists()
    with pytest.raises(TaskError) as error:
        manager.cancel(active.task_id)
    assert error.value.code == "task_not_found"


def test_timing_records_success_and_cancels_exception(tmp_path: Path):
    manager = TaskManager(tmp_path)

    with manager.timing("build") as active:
        assert manager.status(active.task_id).task_type == "build"
    assert len(read_history(tmp_path)) == 1

    with pytest.raises(RuntimeError, match="boom"):
        with manager.timing("review"):
            raise RuntimeError("boom")

    assert manager.status() is None
    assert len(read_history(tmp_path)) == 1


def test_task_type_and_configuration_validation(tmp_path: Path):
    manager = TaskManager(tmp_path)
    assert manager.start("  build  ").task_type == "build"
    with pytest.raises(ValueError):
        manager.start("   ")
    with pytest.raises(ValueError):
        manager.estimate("")

    for value in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            TaskManager(tmp_path, retention_limit=value)
    for value in (-1, True, math.inf, math.nan):
        with pytest.raises(ValueError):
            TaskManager(tmp_path, lock_timeout=value)


def test_retention_is_independent_per_task_type(tmp_path: Path):
    manager = TaskManager(tmp_path, retention_limit=2)
    first = complete_task(manager, "build", 1)
    second = complete_task(manager, "build", 2)
    third = complete_task(manager, "build", 3)
    review_first = complete_task(manager, "review", 4)
    review_second = complete_task(manager, "review", 5)

    rows = read_history(tmp_path)
    assert [row["task_id"] for row in rows] == [
        second.task_id,
        third.task_id,
        review_first.task_id,
        review_second.task_id,
    ]
    assert manager.estimate("build").sample_count == 2
    assert manager.estimate("review").sample_count == 2
    assert first.task_id not in {row["task_id"] for row in rows}


def test_unlimited_history_and_lower_limit(tmp_path: Path):
    unlimited = TaskManager(tmp_path, retention_limit=None)
    completed = [complete_task(unlimited, "build", value) for value in (1, 2, 3)]
    assert len(read_history(tmp_path)) == 3

    limited = TaskManager(tmp_path, retention_limit=1)
    assert limited.estimate("build").sample_count == 3
    newest = complete_task(limited, "build", 4)
    assert [row["task_id"] for row in read_history(tmp_path)] == [newest.task_id]
    assert limited.estimate("build").sample_count == 1
    assert completed[0].task_id != newest.task_id


def test_v1_state_is_read_without_eager_migration(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    state = read_state(tmp_path)
    v1 = {"version": 1, "active": state["tasks"][active.task_id]}
    write_state(tmp_path, v1)
    before = (tmp_path / "active.json").read_bytes()

    assert manager.status().task_id == active.task_id
    assert manager.estimate("build").status == "no_data"
    assert (tmp_path / "active.json").read_bytes() == before

    second = manager.start("review")
    migrated = read_state(tmp_path)
    assert migrated["version"] == 2
    assert set(migrated["tasks"]) == {active.task_id, second.task_id}


def test_v1_empty_state_is_compatible(tmp_path: Path):
    write_state(tmp_path, {"version": 1, "active": None})
    before = (tmp_path / "active.json").read_bytes()
    manager = TaskManager(tmp_path)

    assert manager.status() is None
    assert manager.list_active() == ()
    assert (tmp_path / "active.json").read_bytes() == before


@pytest.mark.parametrize(
    "state",
    [
        {"version": 99, "tasks": {}},
        {"version": 2, "tasks": []},
        {"version": 2, "tasks": {"a": {"task_id": "b"}}},
        {
            "version": 2,
            "tasks": {
                "a": {
                    "task_id": "a",
                    "task_type": "build",
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "start_monotonic_ns": True,
                }
            },
        },
    ],
)
def test_corrupt_state_is_not_discarded(tmp_path: Path, state: dict[str, Any]):
    write_state(tmp_path, state)
    before = (tmp_path / "active.json").read_bytes()

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).stop()

    assert error.value.code == "invalid_state"
    assert (tmp_path / "active.json").read_bytes() == before


@pytest.mark.parametrize("duration", ["-1", "NaN", "inf", "not-a-number"])
def test_corrupt_history_is_rejected_without_modification(tmp_path: Path, duration: str):
    row = make_history_row("task-1", "build", 10)
    row["duration_seconds"] = duration
    write_history(tmp_path, [row])
    before = (tmp_path / "history.csv").read_bytes()

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).estimate("build")

    assert error.value.code == "invalid_history"
    assert (tmp_path / "history.csv").read_bytes() == before


def test_wrong_history_schema_and_duplicate_ids_are_rejected(tmp_path: Path):
    write_history(tmp_path, [], columns=["timestamp", "task_type"])
    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).estimate("build")
    assert error.value.code == "invalid_history"

    row = make_history_row("task-1", "build", 10)
    write_history(tmp_path, [row, row])
    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).estimate("build")
    assert error.value.code == "invalid_history"


def test_history_directory_preserves_active_task(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    state_before = (tmp_path / "active.json").read_bytes()
    (tmp_path / "history.csv").mkdir()

    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "storage_error"
    assert (tmp_path / "active.json").read_bytes() == state_before


def test_staging_failure_preserves_state_and_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    manager = TaskManager(tmp_path)
    complete_task(manager, "build", 1)
    active = manager.start("review")
    state_before = (tmp_path / "active.json").read_bytes()
    history_before = (tmp_path / "history.csv").read_bytes()

    def fail_log(self, data):
        print("staging failed")

    monkeypatch.setattr(PLogger, "log", fail_log)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "history_write_failed"
    assert (tmp_path / "active.json").read_bytes() == state_before
    assert (tmp_path / "history.csv").read_bytes() == history_before


def test_atomic_history_failure_preserves_state_and_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager = TaskManager(tmp_path)
    complete_task(manager, "build", 1)
    active = manager.start("review")
    state_before = (tmp_path / "active.json").read_bytes()
    history_before = (tmp_path / "history.csv").read_bytes()

    def fail_replace(source, destination):
        raise OSError("replace failed")

    monkeypatch.setattr("plogger.tasks.os.replace", fail_replace)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "storage_error"
    assert (tmp_path / "active.json").read_bytes() == state_before
    assert (tmp_path / "history.csv").read_bytes() == history_before


def test_stop_recovers_committed_history_without_duplicate(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    row = make_history_row(
        active.task_id,
        "build",
        12,
        started_at=datetime.fromisoformat(active.started_at),
    )
    write_history(tmp_path, [row])

    recovered = manager.stop(active.task_id)

    assert recovered.recovered is True
    assert recovered.duration_seconds == 12
    assert manager.status() is None
    assert len(read_history(tmp_path)) == 1


def test_recovery_conflict_preserves_active_state(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    row = make_history_row(active.task_id, "review", 12)
    write_history(tmp_path, [row])
    state_before = (tmp_path / "active.json").read_bytes()

    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "invalid_history"
    assert (tmp_path / "active.json").read_bytes() == state_before
    assert read_history(tmp_path) == [row]


def test_clock_moving_backwards_is_rejected(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    state = read_state(tmp_path)
    state["tasks"][active.task_id]["start_monotonic_ns"] = time.monotonic_ns() + 1_000_000_000
    write_state(tmp_path, state)
    before = (tmp_path / "active.json").read_bytes()

    with pytest.raises(TaskError) as error:
        manager.status(active.task_id)
    assert error.value.code == "clock_error"
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)
    assert error.value.code == "clock_error"
    assert (tmp_path / "active.json").read_bytes() == before


def test_multiple_instances_are_safe_across_threads(tmp_path: Path):
    managers = [TaskManager(tmp_path) for _ in range(4)]

    with ThreadPoolExecutor(max_workers=4) as executor:
        active = list(executor.map(lambda index: managers[index % 4].start("build"), range(8)))
    assert len(managers[0].list_active()) == 8

    with ThreadPoolExecutor(max_workers=4) as executor:
        completed = list(
            executor.map(
                lambda task: managers[0].stop(task.task_id),
                active,
            )
        )

    assert len(completed) == 8
    assert len(read_history(tmp_path)) == 8
    assert managers[1].status() is None


def test_empty_history_file_is_treated_as_empty(tmp_path: Path):
    (tmp_path / "history.csv").touch()
    estimate = TaskManager(tmp_path).estimate("build")
    assert estimate.status == "no_data"
    assert estimate.sample_count == 0


@pytest.mark.parametrize(
    "state",
    [
        [],
        {"version": "2", "tasks": {}},
        {"version": 2, "active": None},
        {"version": 2, "tasks": {"": {}}},
        {
            "version": 2,
            "tasks": {
                "a": {
                    "task_id": "b",
                    "task_type": "build",
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "start_monotonic_ns": 1,
                }
            },
        },
        {
            "version": 2,
            "tasks": {
                "a": {
                    "task_id": True,
                    "task_type": "build",
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "start_monotonic_ns": 1,
                }
            },
        },
        {
            "version": 2,
            "tasks": {
                "a": {
                    "task_id": "a",
                    "task_type": None,
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "start_monotonic_ns": 1,
                }
            },
        },
        {
            "version": 2,
            "tasks": {
                "a": {
                    "task_id": "a",
                    "task_type": "build",
                    "started_at": 123,
                    "start_monotonic_ns": 1,
                }
            },
        },
        {
            "version": 2,
            "tasks": {
                "a": {
                    "task_id": "a",
                    "task_type": "build",
                    "started_at": "2026-01-01T00:00:00",
                    "start_monotonic_ns": 1,
                }
            },
        },
        {
            "version": 2,
            "tasks": {
                "a": {
                    "task_id": "a",
                    "task_type": "build",
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "start_monotonic_ns": -1,
                }
            },
        },
    ],
)
def test_state_record_validation_rejects_malformed_entries(tmp_path: Path, state: Any):
    write_state(tmp_path, state)

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).status()

    assert error.value.code == "invalid_state"


def test_state_path_being_a_directory_is_invalid(tmp_path: Path):
    (tmp_path / "active.json").mkdir()

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).status()

    assert error.value.code == "invalid_state"


@pytest.mark.parametrize(
    "line",
    [
        "not-a-date,task-1,build,2026-01-01T00:00:00+00:00,2026-01-01T00:00:10+00:00,10",
        "2026-01-01T00:00:00,,build,2026-01-01T00:00:00+00:00,2026-01-01T00:00:10+00:00,10",
        "2026-01-01T00:00:00,task-1,,2026-01-01T00:00:00+00:00,2026-01-01T00:00:10+00:00,10",
        "2026-01-01T00:00:00,task-1,build,bad-time,2026-01-01T00:00:10+00:00,10",
        "2026-01-01T00:00:00,task-1,build,2026-01-01T00:00:00,2026-01-01T00:00:10+00:00,10",
        "2026-01-01T00:00:00,task-1,build,2026-01-01T00:00:00+00:00,2026-01-01T00:00:10,10",
        "2026-01-01T00:00:00,task-1,build",
    ],
)
def test_history_row_validation_rejects_malformed_values(tmp_path: Path, line: str):
    (tmp_path / "history.csv").write_text(
        ",".join(CSV_COLUMNS) + "\n" + line + "\n",
        encoding="utf-8",
    )

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).estimate("build")

    assert error.value.code == "invalid_history"


def test_history_unicode_error_is_rejected(tmp_path: Path):
    (tmp_path / "history.csv").write_bytes(
        f"{','.join(CSV_COLUMNS)}\n".encode("utf-8") + b"broken,\xff\xfe\n"
    )

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).estimate("build")

    assert error.value.code == "invalid_history"


def test_missing_directory_operations_do_not_create_data(tmp_path: Path):
    for path, operation in [
        (tmp_path / "status", lambda manager: manager.status("task-1")),
        (tmp_path / "cancel", lambda manager: manager.cancel("task-1")),
        (tmp_path / "stop", lambda manager: manager.stop("task-1")),
    ]:
        manager = TaskManager(path)
        with pytest.raises(TaskError):
            operation(manager)
        assert not path.exists()


def test_existing_empty_directory_has_no_active_task(tmp_path: Path):
    data_dir = tmp_path / "empty"
    data_dir.mkdir()

    with pytest.raises(TaskError) as error:
        TaskManager(data_dir).stop()

    assert error.value.code == "no_active_task"


def test_task_type_must_be_a_string(tmp_path: Path):
    with pytest.raises(ValueError):
        TaskManager(tmp_path).start(None)


def test_non_directory_data_path_is_storage_error(tmp_path: Path):
    data_path = tmp_path / "file"
    data_path.write_text("", encoding="utf-8")

    with pytest.raises(TaskError) as error:
        TaskManager(data_path).status()

    assert error.value.code == "storage_error"


def test_constructor_can_wrap_directory_resolution_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    def fail_resolve(*args, **kwargs):
        raise RuntimeError("resolution failed")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path)

    assert error.value.code == "storage_error"


def test_directory_inspection_failure_is_storage_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    data_dir = tmp_path / "tasks"
    data_dir.mkdir()
    manager = TaskManager(data_dir)

    def fail_exists(*args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "exists", fail_exists)
    with pytest.raises(TaskError) as error:
        manager.status()

    assert error.value.code == "storage_error"


def test_directory_creation_failure_is_storage_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    def fail_mkdir(*args, **kwargs):
        raise OSError("cannot create")

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)
    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path / "new").start("build")

    assert error.value.code == "storage_error"


def test_lock_path_being_a_directory_is_storage_error(tmp_path: Path):
    (tmp_path / ".tasks.lock").mkdir()

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).status()

    assert error.value.code == "storage_error"


def test_lock_initialization_failure_is_storage_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    def fail_fsync(*args, **kwargs):
        raise OSError("fsync failed")

    monkeypatch.setattr(task_module.os, "fsync", fail_fsync)
    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).status()

    assert error.value.code == "storage_error"


def test_non_contention_lock_failure_is_storage_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    def fail_lock(*args, **kwargs):
        raise OSError(1, "unexpected lock error")

    if os.name == "nt":
        monkeypatch.setattr(task_module.msvcrt, "locking", fail_lock)
    else:
        monkeypatch.setattr(task_module.fcntl, "flock", fail_lock)

    with pytest.raises(TaskError) as error:
        TaskManager(tmp_path).status()

    assert error.value.code == "storage_error"


def test_unlock_failure_does_not_mask_successful_operation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    calls = []

    if os.name == "nt":
        import msvcrt

        original_locking = msvcrt.locking

        def fake_locking(fileno, mode, length):
            calls.append(mode)
            if mode == msvcrt.LK_UNLCK:
                raise OSError(1, "unlock failed")
            return original_locking(fileno, mode, length)

        monkeypatch.setattr(task_module.msvcrt, "locking", fake_locking)
    else:
        import fcntl

        original_flock = fcntl.flock

        def fake_flock(fileno, mode):
            calls.append(mode)
            if mode == fcntl.LOCK_UN:
                raise OSError(1, "unlock failed")
            return original_flock(fileno, mode)

        monkeypatch.setattr(task_module.fcntl, "flock", fake_flock)

    assert TaskManager(tmp_path).status() is None
    assert calls


def test_staging_constructor_failure_preserves_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager = TaskManager(tmp_path)
    complete_task(manager, "build", 1)
    active = manager.start("review")
    state_before = (tmp_path / "active.json").read_bytes()

    class BrokenLogger:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("constructor failed")

    monkeypatch.setattr(task_module, "PLogger", BrokenLogger)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "history_write_failed"
    assert (tmp_path / "active.json").read_bytes() == state_before


def test_staging_file_descriptor_failure_cleans_temporary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager = TaskManager(tmp_path)
    active = manager.start("build")

    def fail_fdopen(*args, **kwargs):
        raise OSError("cannot open staging file")

    monkeypatch.setattr(task_module.os, "fdopen", fail_fdopen)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "history_write_failed"
    assert not list(tmp_path.glob(".history-stage-*"))


def test_written_history_mismatch_preserves_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    state_before = (tmp_path / "active.json").read_bytes()
    original_log = PLogger.log

    def log_wrong_task(self, data):
        original_log(self, {**data, "task_id": "different-task"})

    monkeypatch.setattr(PLogger, "log", log_wrong_task)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "history_write_failed"
    assert (tmp_path / "active.json").read_bytes() == state_before
    assert not (tmp_path / "history.csv").exists()


def test_final_history_write_failure_preserves_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager = TaskManager(tmp_path)
    complete_task(manager, "build", 1)
    active = manager.start("review")
    state_before = (tmp_path / "active.json").read_bytes()
    history_before = (tmp_path / "history.csv").read_bytes()
    original_mkstemp = tempfile.mkstemp

    def fail_history_mkstemp(*args, prefix=None, **kwargs):
        if prefix and prefix.startswith(".history.csv-"):
            raise OSError("final write failed")
        return original_mkstemp(*args, prefix=prefix, **kwargs)

    monkeypatch.setattr(task_module.tempfile, "mkstemp", fail_history_mkstemp)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "storage_error"
    assert (tmp_path / "active.json").read_bytes() == state_before
    assert (tmp_path / "history.csv").read_bytes() == history_before


def test_durable_history_read_failure_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager = TaskManager(tmp_path)
    complete_task(manager, "build", 1)
    active = manager.start("review")
    state_before = (tmp_path / "active.json").read_bytes()
    original_read = task_module._read_history
    history_calls = 0

    def fail_durable_read(path: Path):
        nonlocal history_calls
        if path.name == "history.csv":
            history_calls += 1
            if history_calls == 2:
                raise TaskError("storage_error", "cannot verify durable history")
        return original_read(path)

    monkeypatch.setattr(task_module, "_read_history", fail_durable_read)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "history_write_failed"
    assert (tmp_path / "active.json").read_bytes() == state_before


def test_durable_history_content_mismatch_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    manager = TaskManager(tmp_path)
    complete_task(manager, "build", 1)
    active = manager.start("review")
    state_before = (tmp_path / "active.json").read_bytes()
    original_read = task_module._read_history
    history_calls = 0

    def corrupt_durable_read(path: Path):
        nonlocal history_calls
        rows = original_read(path)
        if path.name == "history.csv":
            history_calls += 1
            if history_calls == 2:
                return [*rows, make_history_row("verify-mismatch", "other", 1)]
        return rows

    monkeypatch.setattr(task_module, "_read_history", corrupt_durable_read)
    with pytest.raises(TaskError) as error:
        manager.stop(active.task_id)

    assert error.value.code == "history_write_failed"
    assert (tmp_path / "active.json").read_bytes() == state_before


def test_timing_still_raises_when_cancellation_fails(tmp_path: Path):
    class FailingCancelManager(TaskManager):
        def cancel(self, task_id: str) -> None:
            raise TaskError("storage_error", "cancellation failed")

    manager = FailingCancelManager(tmp_path)

    with pytest.raises(RuntimeError, match="original"):
        with manager.timing("build"):
            raise RuntimeError("original")

    assert len(manager.list_active()) == 1
