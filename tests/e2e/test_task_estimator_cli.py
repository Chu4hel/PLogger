import csv
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "examples" / "task_estimator.py"
CSV_COLUMNS = [
    "timestamp",
    "task_id",
    "task_type",
    "started_at",
    "ended_at",
    "duration_seconds",
]


def run_cli(
    data_dir: Path,
    *args: str,
    expected_code: int = 0,
    json_output: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    source_path = str(ROOT / "src")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (source_path, env.get("PYTHONPATH", "")) if part
    )
    command = [sys.executable, str(SCRIPT), "--data-dir", str(data_dir)]
    if json_output:
        command.append("--json")
    command.extend(args)
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == expected_code, result.stderr or result.stdout
    return result


def json_result(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    return json.loads(result.stdout)


def read_state(data_dir: Path) -> dict[str, Any]:
    return json.loads((data_dir / "active.json").read_text(encoding="utf-8"))


def write_state(data_dir: Path, state: dict[str, Any]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "active.json").write_text(
        json.dumps(state, ensure_ascii=False),
        encoding="utf-8",
    )


def set_elapsed(data_dir: Path, task_id: str, seconds: float) -> None:
    state = read_state(data_dir)
    state["tasks"][task_id]["start_monotonic_ns"] = (
        time.monotonic_ns() - round(seconds * 1_000_000_000)
    )
    write_state(data_dir, state)


def read_history(data_dir: Path) -> list[dict[str, str]]:
    history_path = data_dir / "history.csv"
    if not history_path.exists():
        return []
    with history_path.open("r", newline="", encoding="utf-8") as history_file:
        return list(csv.DictReader(history_file))


def make_history_row(
    task_id: str,
    task_type: str,
    duration_seconds: float,
    started_at: Optional[datetime] = None,
) -> dict[str, str]:
    started_at = started_at or datetime.now(timezone.utc)
    ended_at = started_at + timedelta(seconds=duration_seconds)
    return {
        "timestamp": datetime.now().isoformat(),
        "task_id": task_id,
        "task_type": task_type,
        "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat(),
        "duration_seconds": str(duration_seconds),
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


def complete_task(
    data_dir: Path,
    task_type: str,
    seconds: float,
    retention: Optional[int] = None,
) -> dict[str, Any]:
    global_args = ("--retention", str(retention)) if retention is not None else ()
    started = json_result(run_cli(data_dir, *global_args, "start", task_type))
    set_elapsed(data_dir, started["task_id"], seconds)
    completed = json_result(run_cli(data_dir, *global_args, "stop"))
    assert completed["task_id"] == started["task_id"]
    assert completed["duration_seconds"] == pytest.approx(seconds, abs=5)
    return completed


def test_help_and_empty_estimate_are_read_only(tmp_path: Path):
    data_dir = tmp_path / "missing"
    help_result = run_cli(data_dir, "--help")
    for command in ("start", "status", "list", "stop", "estimate"):
        assert command in help_result.stdout
    assert "--retention" in help_result.stdout

    estimate = json_result(run_cli(data_dir, "estimate", "build"))
    assert estimate == {
        "task_type": "build",
        "estimate_seconds": None,
        "median_seconds": None,
        "min_seconds": None,
        "max_seconds": None,
        "mean_seconds": None,
        "p90_seconds": None,
        "stdev_seconds": None,
        "sample_count": 0,
        "status": "no_data",
    }
    assert not data_dir.exists()


def test_full_lifecycle_across_processes(tmp_path: Path):
    data_dir = tmp_path / "demo"
    started = json_result(run_cli(data_dir, "start", "image_processing"))
    assert started["status"] == "started"
    assert started["active"] is True
    assert read_state(data_dir)["tasks"][started["task_id"]]["task_id"] == started["task_id"]

    status = json_result(run_cli(data_dir, "status"))
    assert status["active"] is True
    assert status["task_id"] == started["task_id"]
    assert math.isfinite(status["elapsed_seconds"])
    assert status["elapsed_seconds"] >= 0

    completed = json_result(run_cli(data_dir, "stop"))
    assert completed["status"] == "completed"
    assert completed["recovered"] is False
    assert math.isfinite(completed["duration_seconds"])
    assert completed["duration_seconds"] >= 0
    assert read_state(data_dir)["tasks"] == {}

    rows = read_history(data_dir)
    assert len(rows) == 1
    row = rows[0]
    assert list(row) == CSV_COLUMNS
    assert row["task_id"] == started["task_id"]
    assert row["task_type"] == "image_processing"
    assert row["started_at"] == started["started_at"]
    assert row["ended_at"] == completed["ended_at"]
    assert float(row["duration_seconds"]) == completed["duration_seconds"]
    assert datetime.fromisoformat(row["timestamp"]).tzinfo is None
    assert datetime.fromisoformat(row["started_at"]).utcoffset() == timedelta(0)
    assert datetime.fromisoformat(row["ended_at"]).utcoffset() == timedelta(0)

    estimate = json_result(run_cli(data_dir, "estimate", "image_processing"))
    assert estimate["status"] == "preliminary"
    assert estimate["sample_count"] == 1
    assert estimate["estimate_seconds"] == pytest.approx(completed["duration_seconds"])
    assert estimate["median_seconds"] == estimate["estimate_seconds"]
    assert estimate["max_seconds"] == pytest.approx(completed["duration_seconds"])
    assert estimate["stdev_seconds"] is None


def test_ambiguous_transitions_preserve_state(tmp_path: Path):
    data_dir = tmp_path / "demo"
    first = json_result(run_cli(data_dir, "start", "build"))
    second = json_result(run_cli(data_dir, "start", "review"))
    assert first["task_id"] != second["task_id"]
    state_before = (data_dir / "active.json").read_bytes()

    for command in ("status", "stop"):
        result = run_cli(data_dir, command, expected_code=3)
        assert result.stdout == ""
        assert json.loads(result.stderr)["error"]["code"] == "task_id_required"
        assert (data_dir / "active.json").read_bytes() == state_before

    fresh_dir = tmp_path / "fresh"
    stopped = run_cli(fresh_dir, "stop", expected_code=4)
    assert stopped.stdout == ""
    assert json.loads(stopped.stderr)["error"]["code"] == "no_active_task"
    assert not fresh_dir.exists()


def test_list_and_task_id_selection(tmp_path: Path):
    data_dir = tmp_path / "demo"
    first = json_result(run_cli(data_dir, "start", "build"))
    second = json_result(run_cli(data_dir, "start", "review"))

    listed = json_result(run_cli(data_dir, "list"))
    assert {task["task_id"] for task in listed["tasks"]} == {first["task_id"], second["task_id"]}

    selected = json_result(run_cli(data_dir, "status", "--task-id", first["task_id"]))
    assert selected["task_type"] == "build"
    completed = json_result(run_cli(data_dir, "stop", "--task-id", first["task_id"]))
    assert completed["task_id"] == first["task_id"]
    assert json_result(run_cli(data_dir, "status"))["task_id"] == second["task_id"]
    json_result(run_cli(data_dir, "stop"))
    assert json_result(run_cli(data_dir, "list")) == {"tasks": []}


def test_projects_are_isolated_by_data_directory(tmp_path: Path):
    first_project = tmp_path / "first"
    second_project = tmp_path / "second"
    complete_task(first_project, "build", 12)

    first = json_result(run_cli(first_project, "estimate", "build"))
    second = json_result(run_cli(second_project, "estimate", "build"))
    assert first["sample_count"] == 1
    assert first["estimate_seconds"] == pytest.approx(12, abs=5)
    assert second["status"] == "no_data"
    assert second["sample_count"] == 0


def test_median_uses_only_the_same_task_type(tmp_path: Path):
    data_dir = tmp_path / "demo"
    for duration in (10, 100, 20):
        complete_task(data_dir, "build", duration)
    complete_task(data_dir, "review", 999)

    estimate = json_result(run_cli(data_dir, "estimate", "build"))
    assert estimate["status"] == "ready"
    assert estimate["sample_count"] == 3
    assert estimate["estimate_seconds"] == pytest.approx(20, abs=5)
    assert estimate["median_seconds"] == pytest.approx(20, abs=5)
    assert estimate["min_seconds"] == pytest.approx(10, abs=5)
    assert estimate["max_seconds"] == pytest.approx(100, abs=5)

    other = json_result(run_cli(data_dir, "estimate", "Build"))
    assert other["status"] == "no_data"
    assert other["sample_count"] == 0


def test_even_sample_median_is_average_of_middle_values(tmp_path: Path):
    data_dir = tmp_path / "demo"
    for duration in (10, 20, 30, 40):
        complete_task(data_dir, "build", duration)

    estimate = json_result(run_cli(data_dir, "estimate", "build"))
    assert estimate["status"] == "ready"
    assert estimate["sample_count"] == 4
    assert estimate["estimate_seconds"] == pytest.approx(25, abs=5)


def test_two_samples_are_still_preliminary(tmp_path: Path):
    data_dir = tmp_path / "demo"
    complete_task(data_dir, "build", 10)
    complete_task(data_dir, "build", 20)

    estimate = json_result(run_cli(data_dir, "estimate", "build"))
    assert estimate["status"] == "preliminary"
    assert estimate["sample_count"] == 2
    assert estimate["estimate_seconds"] == pytest.approx(15, abs=5)
    assert estimate["stdev_seconds"] is not None


def test_retention_option_is_per_task_type(tmp_path: Path):
    data_dir = tmp_path / "demo"
    complete_task(data_dir, "build", 10, retention=1)
    newest_build = complete_task(data_dir, "build", 20, retention=1)
    newest_review = complete_task(data_dir, "review", 30, retention=1)

    rows = read_history(data_dir)
    assert [row["task_id"] for row in rows] == [newest_build["task_id"], newest_review["task_id"]]
    assert json_result(run_cli(data_dir, "estimate", "build"))["sample_count"] == 1
    assert json_result(run_cli(data_dir, "estimate", "review"))["sample_count"] == 1


@pytest.mark.parametrize(
    "args",
    [
        ("start",),
        ("start", ""),
        ("start", "build", "--duration", "5"),
        ("unknown",),
        ("--retention", "0", "start", "build"),
    ],
)
def test_usage_errors_do_not_create_data(tmp_path: Path, args: tuple[str, ...]):
    data_dir = tmp_path / "demo"
    result = run_cli(data_dir, *args, expected_code=2)
    assert result.stdout == ""
    assert not data_dir.exists()


@pytest.mark.parametrize(
    "state_content",
    [
        "{not json",
        json.dumps({"version": 99, "tasks": {}}),
        json.dumps({"version": 2, "tasks": []}),
        json.dumps(
            {
                "version": 2,
                "tasks": {
                    "abc": {
                        "task_id": "abc",
                        "task_type": "build",
                        "started_at": "2026-01-01T00:00:00+00:00",
                        "start_monotonic_ns": "bad",
                    }
                }
            }
        ),
        json.dumps(
            {
                "version": 1,
                "active": {
                    "task_id": "abc",
                    "task_type": "build",
                    "started_at": "not-a-date",
                    "start_monotonic_ns": 1,
                },
            }
        ),
    ],
)
def test_corrupt_active_state_is_not_discarded(tmp_path: Path, state_content: str):
    data_dir = tmp_path / "demo"
    data_dir.mkdir()
    state_path = data_dir / "active.json"
    state_path.write_text(state_content, encoding="utf-8")

    result = run_cli(data_dir, "stop", expected_code=1)
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "invalid_state"
    assert state_path.read_text(encoding="utf-8") == state_content


def test_v1_state_is_lazily_migrated_by_cli(tmp_path: Path):
    data_dir = tmp_path / "demo"
    started = json_result(run_cli(data_dir, "start", "build"))
    state = read_state(data_dir)
    write_state(data_dir, {"version": 1, "active": state["tasks"][started["task_id"]]})
    before = (data_dir / "active.json").read_bytes()

    assert json_result(run_cli(data_dir, "status"))["task_id"] == started["task_id"]
    assert (data_dir / "active.json").read_bytes() == before
    json_result(run_cli(data_dir, "start", "review"))
    assert read_state(data_dir)["version"] == 2
    assert len(read_state(data_dir)["tasks"]) == 2


@pytest.mark.parametrize("duration", ["-1", "NaN", "inf", "not-a-number"])
def test_corrupt_history_is_rejected_without_modification(tmp_path: Path, duration: str):
    data_dir = tmp_path / "demo"
    row = make_history_row("task-1", "build", 10)
    row["duration_seconds"] = duration
    write_history(data_dir, [row])
    history_before = (data_dir / "history.csv").read_bytes()

    result = run_cli(data_dir, "estimate", "build", expected_code=1)
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "invalid_history"
    assert (data_dir / "history.csv").read_bytes() == history_before


def test_wrong_history_schema_is_rejected(tmp_path: Path):
    data_dir = tmp_path / "demo"
    write_history(data_dir, [], columns=["timestamp", "task_type"])
    history_before = (data_dir / "history.csv").read_bytes()

    result = run_cli(data_dir, "estimate", "build", expected_code=1)
    assert json.loads(result.stderr)["error"]["code"] == "invalid_history"
    assert (data_dir / "history.csv").read_bytes() == history_before


def test_history_write_failure_preserves_active_task(tmp_path: Path):
    data_dir = tmp_path / "demo"
    started = json_result(run_cli(data_dir, "start", "build"))
    state_before = (data_dir / "active.json").read_bytes()
    (data_dir / "history.csv").mkdir()

    result = run_cli(data_dir, "stop", "--task-id", started["task_id"], expected_code=1)
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "storage_error"
    assert (data_dir / "active.json").read_bytes() == state_before


def test_stop_recovers_committed_history_without_duplicate(tmp_path: Path):
    data_dir = tmp_path / "demo"
    started = json_result(run_cli(data_dir, "start", "build"))
    active = read_state(data_dir)["tasks"][started["task_id"]]
    row = make_history_row(
        started["task_id"],
        "build",
        12,
        started_at=datetime.fromisoformat(active["started_at"]),
    )
    write_history(data_dir, [row])

    recovered = json_result(run_cli(data_dir, "stop", "--task-id", started["task_id"]))
    assert recovered["status"] == "completed"
    assert recovered["recovered"] is True
    assert recovered["duration_seconds"] == 12
    assert read_state(data_dir)["tasks"] == {}
    assert len(read_history(data_dir)) == 1


def test_unicode_task_type_round_trips(tmp_path: Path):
    data_dir = tmp_path / "demo"
    task_type = "перевод документа"
    complete_task(data_dir, task_type, 5)

    estimate = json_result(run_cli(data_dir, "estimate", task_type))
    assert estimate["task_type"] == task_type
    assert estimate["sample_count"] == 1
    assert estimate["estimate_seconds"] == pytest.approx(5, abs=5)
    assert read_history(data_dir)[0]["task_type"] == task_type


def test_human_output_is_usable(tmp_path: Path):
    data_dir = tmp_path / "demo"
    started = run_cli(data_dir, "start", "build", json_output=False)
    assert "запущена" in started.stdout
    assert started.stderr == ""

    status = run_cli(data_dir, "status", json_output=False)
    assert "Активная задача" in status.stdout
    assert status.stderr == ""

    listed = run_cli(data_dir, "list", json_output=False)
    assert "Активные задачи" in listed.stdout
    assert listed.stderr == ""

    stopped = run_cli(data_dir, "stop", json_output=False)
    assert "завершена" in stopped.stdout
    assert stopped.stderr == ""

    estimate = run_cli(data_dir, "estimate", "build", json_output=False)
    assert "Оценка" in estimate.stdout
    assert "предварительно" in estimate.stdout
    assert "максимум" in estimate.stdout
    assert estimate.stderr == ""
