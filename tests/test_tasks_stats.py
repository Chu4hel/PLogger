import csv
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from plogger.tasks import CSV_COLUMNS, Estimate, TaskManager


def write_durations(data_dir: Path, rows: list[tuple[str, str, float]]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    with (data_dir / "history.csv").open("w", newline="", encoding="utf-8") as history_file:
        writer = csv.DictWriter(history_file, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for task_id, task_type, duration in rows:
            started_at = datetime.now(timezone.utc)
            writer.writerow(
                {
                    "timestamp": datetime.now().isoformat(),
                    "task_id": task_id,
                    "task_type": task_type,
                    "started_at": started_at.isoformat(),
                    "ended_at": (started_at + timedelta(seconds=duration)).isoformat(),
                    "duration_seconds": str(duration),
                }
            )


def test_empty_estimate_has_no_numeric_values(tmp_path: Path):
    data_dir = tmp_path / "missing"
    estimate = TaskManager(data_dir).estimate("build")

    assert estimate.task_type == "build"
    assert estimate.status == "no_data"
    assert estimate.sample_count == 0
    assert estimate.estimate_seconds is None
    assert estimate.median_seconds is None
    assert estimate.min_seconds is None
    assert estimate.max_seconds is None
    assert estimate.mean_seconds is None
    assert estimate.p90_seconds is None
    assert estimate.stdev_seconds is None
    assert not data_dir.exists()


def test_single_sample_is_preliminary_without_stdev(tmp_path: Path):
    write_durations(tmp_path, [("task-1", "build", 12.5)])

    estimate = TaskManager(tmp_path).estimate("build")

    assert estimate.status == "preliminary"
    assert estimate.sample_count == 1
    assert estimate.estimate_seconds == 12.5
    assert estimate.median_seconds == 12.5
    assert estimate.min_seconds == 12.5
    assert estimate.max_seconds == 12.5
    assert estimate.mean_seconds == 12.5
    assert estimate.p90_seconds == 12.5
    assert estimate.stdev_seconds is None


def test_two_samples_use_sample_stdev_and_nearest_rank_p90(tmp_path: Path):
    write_durations(tmp_path, [("task-1", "build", 10), ("task-2", "build", 20)])

    estimate = TaskManager(tmp_path).estimate("build")

    assert estimate.status == "preliminary"
    assert estimate.sample_count == 2
    assert estimate.estimate_seconds == 15
    assert estimate.min_seconds == 10
    assert estimate.max_seconds == 20
    assert estimate.mean_seconds == 15
    assert estimate.p90_seconds == 20
    assert estimate.stdev_seconds == pytest.approx(math.sqrt(50))


def test_even_sample_median_and_extended_statistics(tmp_path: Path):
    write_durations(
        tmp_path,
        [(f"task-{index}", "build", value) for index, value in enumerate((10, 20, 30, 40))],
    )

    estimate = TaskManager(tmp_path).estimate("build")

    assert estimate.status == "ready"
    assert estimate.sample_count == 4
    assert estimate.estimate_seconds == 25
    assert estimate.min_seconds == 10
    assert estimate.max_seconds == 40
    assert estimate.mean_seconds == 25
    assert estimate.p90_seconds == 40
    assert estimate.stdev_seconds == pytest.approx(math.sqrt(500 / 3))


def test_p90_uses_nearest_rank_not_interpolation(tmp_path: Path):
    write_durations(
        tmp_path,
        [(f"task-{value}", "build", value) for value in range(1, 11)],
    )

    estimate = TaskManager(tmp_path).estimate("build")

    assert estimate.p90_seconds == 9
    assert estimate.estimate_seconds == 5.5
    assert estimate.mean_seconds == 5.5


def test_only_exact_task_type_is_used(tmp_path: Path):
    write_durations(
        tmp_path,
        [
            ("task-1", "build", 10),
            ("task-2", "build", 20),
            ("task-3", "review", 999),
        ],
    )
    manager = TaskManager(tmp_path)

    assert manager.estimate("build").sample_count == 2
    assert manager.estimate("Build").status == "no_data"
    assert manager.estimate("review").max_seconds == 999


def test_estimate_is_read_only_for_existing_history(tmp_path: Path):
    write_durations(tmp_path, [("task-1", "build", 10)])
    before = (tmp_path / "history.csv").read_bytes()

    estimate = TaskManager(tmp_path).estimate("build")

    assert isinstance(estimate, Estimate)
    assert (tmp_path / "history.csv").read_bytes() == before
