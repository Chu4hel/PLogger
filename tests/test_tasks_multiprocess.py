import csv
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from plogger.tasks import TaskError, TaskManager


ROOT = Path(__file__).resolve().parents[1]
ENV = os.environ.copy()
ENV["PYTHONPATH"] = os.pathsep.join(
    part for part in (str(ROOT / "src"), ENV.get("PYTHONPATH", "")) if part
)

START_CODE = """
import json
import sys
from dataclasses import asdict
from plogger.tasks import TaskManager
print(json.dumps(asdict(TaskManager(sys.argv[1], lock_timeout=5).start(sys.argv[2]))))
"""

STOP_CODE = """
import json
import sys
from dataclasses import asdict
from plogger.tasks import TaskError, TaskManager
try:
    result = asdict(TaskManager(sys.argv[1], lock_timeout=5).stop(sys.argv[2]))
except TaskError as error:
    result = {"error": error.code}
print(json.dumps(result))
"""

HOLD_LOCK_CODE = """
import sys
import time
from pathlib import Path
from plogger.tasks import _file_lock
with _file_lock(Path(sys.argv[1]) / ".tasks.lock", 1):
    Path(sys.argv[2]).touch()
    time.sleep(0.4)
"""


def command(code: str, *args: Any) -> list[str]:
    return [sys.executable, "-c", code, *(str(argument) for argument in args)]


def spawn(code: str, *args: Any) -> subprocess.Popen[str]:
    return subprocess.Popen(
        command(code, *args),
        cwd=ROOT,
        env=ENV,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def collect(process: subprocess.Popen[str]) -> dict[str, Any]:
    stdout, stderr = process.communicate(timeout=15)
    assert process.returncode == 0, stderr or stdout
    return json.loads(stdout)


def read_history(data_dir: Path) -> list[dict[str, str]]:
    with (data_dir / "history.csv").open("r", newline="", encoding="utf-8") as history_file:
        return list(csv.DictReader(history_file))


def test_concurrent_processes_can_start_tasks(tmp_path: Path):
    processes = [spawn(START_CODE, tmp_path, "build") for _ in range(6)]

    active = [collect(process) for process in processes]

    assert len({task["task_id"] for task in active}) == 6
    assert len(TaskManager(tmp_path).list_active()) == 6


def test_concurrent_processes_can_stop_different_tasks(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = [manager.start("build") for _ in range(4)]
    processes = [spawn(STOP_CODE, tmp_path, task.task_id) for task in active]

    completed = [collect(process) for process in processes]

    assert {task["task_id"] for task in completed} == {task.task_id for task in active}
    assert manager.list_active() == ()
    assert len(read_history(tmp_path)) == 4


def test_concurrent_stops_of_same_task_do_not_duplicate_history(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    processes = [spawn(STOP_CODE, tmp_path, active.task_id) for _ in range(2)]

    results = [collect(process) for process in processes]

    assert sum("task_id" in result for result in results) == 1
    assert sum(result.get("error") == "task_not_found" for result in results) == 1
    assert len(read_history(tmp_path)) == 1
    assert manager.status() is None


def test_cross_process_lock_timeout_and_release(tmp_path: Path):
    signal = tmp_path / "locked"
    holder = spawn(HOLD_LOCK_CODE, tmp_path, signal)
    deadline = time.monotonic() + 5
    while not signal.exists():
        if holder.poll() is not None:
            pytest.fail("Lock holder exited before acquiring the lock")
        if time.monotonic() >= deadline:
            holder.kill()
            pytest.fail("Lock holder did not start in time")
        time.sleep(0.01)

    manager = TaskManager(tmp_path, lock_timeout=0.05)
    with pytest.raises(TaskError) as error:
        manager.status()
    assert error.value.code == "lock_timeout"

    stdout, stderr = holder.communicate(timeout=5)
    assert holder.returncode == 0, stderr or stdout
    assert manager.status() is None


def test_lock_file_is_not_removed_between_operations(tmp_path: Path):
    manager = TaskManager(tmp_path)
    active = manager.start("build")
    manager.stop(active.task_id)

    assert (tmp_path / ".tasks.lock").is_file()
    assert manager.estimate("build").sample_count == 1
