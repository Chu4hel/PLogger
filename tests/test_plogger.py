# tests/test_plogger.py
import csv
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any

import pytest
from pydantic import BaseModel, Field
from plogger import PLogger


class RequestMetric(BaseModel):
    """Pydantic-модель метрики запроса для интеграционного теста."""

    event: str
    duration: int = Field(ge=0)
    status: str


@pytest.fixture
def log_dir(tmp_path: Path) -> Path:
    """Создает временную директорию для логов."""
    log_dir_path = tmp_path / "test_logs"
    log_dir_path.mkdir()
    return log_dir_path


def read_log_file(log_path: Path) -> List[Dict[str, Any]]:
    """Читает CSV лог-файл и возвращает список словарей."""
    if not log_path.exists() or log_path.stat().st_size == 0:
        return []
    with log_path.open('r', newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        return list(reader)


def test_initialization(log_dir: Path):
    """Тестирует создание логгера, файла и заголовка."""
    log_path = log_dir / "init_test.csv"
    header = ["event", "duration"]

    if log_path.exists():
        log_path.unlink()
    assert not log_path.exists()

    PLogger(log_path=log_path, header=header, max_entries=10)

    assert log_path.parent.exists()
    assert log_path.exists()

    with log_path.open('r', newline='', encoding='utf-8') as f:
        reader = csv.reader(f)
        read_header = next(reader)
        assert read_header == ["timestamp"] + header


def test_invalid_rotation_strategy(log_dir: Path):
    """Тестирует выброс исключения при неизвестной стратегии ротации."""
    with pytest.raises(ValueError, match="Unknown rotation strategy: invalid_strategy"):
        PLogger(
            log_path=log_dir / "invalid.csv",
            header=["col1"],
            max_entries=1,
            rotation_strategy='invalid_strategy'
        )


def test_max_entries_property(log_dir: Path):
    """Тестирует геттер и сеттер для max_entries."""
    logger = PLogger(log_path=log_dir / "prop.csv", header=["col1"], max_entries=10)
    assert logger.max_entries == 10

    logger.max_entries = 20
    assert logger.max_entries == 20


def test_basic_logging(log_dir: Path):
    """Тестирует базовую запись в лог без ротации."""
    log_path = log_dir / "basic.csv"
    header = ["message", "code"]
    logger = PLogger(log_path=log_path, header=header, max_entries=5)

    logger.log({"message": "hello", "code": 100})
    time.sleep(0.01)
    logger.log({"message": "world", "code": None, "extra": "ignored"})  # Тест с None и лишним полем
    time.sleep(0.01)
    logger.log({"message": "test"})  # Тест с отсутствующим полем

    lines = read_log_file(log_path)
    assert len(lines) == 3
    assert lines[0]["code"] == "100" and lines[1]["code"] == "" and lines[2]["code"] == ""


def test_fifo_rotation(log_dir: Path):
    """Тестирует FIFO стратегию ротации."""
    log_path = log_dir / "fifo.csv"
    logger = PLogger(log_path=log_path, header=["value"], max_entries=3, rotation_strategy='fifo')
    for i in range(1, 5):
        logger.log({"value": i})
        time.sleep(0.01)
    lines = read_log_file(log_path)
    assert len(lines) == 3
    assert [d['value'] for d in lines] == ["2", "3", "4"]


def test_no_rotation_with_max_entries_zero(log_dir: Path):
    """Тестирует, что ротация отключена, если max_entries=0."""
    log_path = log_dir / "no_rotation.csv"
    logger = PLogger(log_path=log_path, header=["value"], max_entries=0)
    for i in range(5):
        logger.log({"value": i})
    lines = read_log_file(log_path)
    assert len(lines) == 5


def test_metric_rotation(log_dir: Path):
    """Тестирует ротацию по метрике ('by_metric')."""
    log_path = log_dir / "metric.csv"
    logger = PLogger(
        log_path=log_path,
        header=["endpoint", "latency"],
        max_entries=4,
        rotation_strategy='by_metric',
        metric_column='latency'
    )

    # 10, 100, 105, 110
    logger.log({"endpoint": "/a", "latency": 10})
    time.sleep(0.01)
    logger.log({"endpoint": "/b", "latency": 100})
    time.sleep(0.01)
    logger.log({"endpoint": "/c", "latency": 105})
    time.sleep(0.01)
    logger.log({"endpoint": "/d", "latency": 110})
    time.sleep(0.01)
    logger.log({"endpoint": "/e", "latency": 106})
    lines = read_log_file(log_path)
    assert len(lines) == 4
    assert "105" not in [d['latency'] for d in lines]
    assert sorted([float(d['latency']) for d in lines]) == [10.0, 100.0, 106.0, 110.0]


def test_metric_rotation_fallback_on_none_column(log_dir: Path):
    """Тестирует fallback 'by_metric' на FIFO, если metric_column=None."""
    log_path = log_dir / "metric_fallback_none.csv"
    logger = PLogger(log_path=log_path, header=["msg"], max_entries=2, rotation_strategy='by_metric',
                     metric_column=None)
    logger.log({"msg": "a"});
    time.sleep(0.01)
    logger.log({"msg": "b"});
    time.sleep(0.01)
    logger.log({"msg": "c"})
    lines = read_log_file(log_path)
    assert [line['msg'] for line in lines] == ['b', 'c']


def test_metric_rotation_fallback_on_invalid_column(log_dir: Path):
    """Тестирует fallback 'by_metric' на FIFO, если metric_column нет в header."""
    log_path = log_dir / "metric_fallback_invalid_col.csv"
    logger = PLogger(log_path=log_path, header=["msg"], max_entries=2, rotation_strategy='by_metric',
                     metric_column="invalid_column")
    logger.log({"msg": "a"});
    time.sleep(0.01)
    logger.log({"msg": "b"});
    time.sleep(0.01)
    logger.log({"msg": "c"})
    lines = read_log_file(log_path)
    assert [line['msg'] for line in lines] == ['b', 'c']


def test_metric_rotation_single_valid_metric_fallback(log_dir: Path):
    """Тестирует fallback 'by_metric' на FIFO, если валидных метрик < 2."""
    log_path = log_dir / "metric_single_valid.csv"
    logger = PLogger(log_path=log_path, header=["msg", "latency"], max_entries=2, rotation_strategy='by_metric',
                     metric_column='latency')
    logger.log({"msg": "a", "latency": 10});
    time.sleep(0.01)
    logger.log({"msg": "b", "latency": "invalid"});
    time.sleep(0.01)
    logger.log({"msg": "c", "latency": "another_invalid"})
    lines = read_log_file(log_path)
    assert [line['msg'] for line in lines] == ['b', 'c']


def test_group_metric_rotation(log_dir: Path):
    """Тестирует ротацию по группе и метрике ('by_group_metric')."""
    log_path = log_dir / "group_metric.csv"
    logger = PLogger(log_path=log_path, header=["task_type", "duration"], max_entries=4,
                     rotation_strategy='by_group_metric', group_column='task_type', metric_column='duration')
    logger.log({"task_type": "A", "duration": 1.0});
    time.sleep(0.01)
    logger.log({"task_type": "B", "duration": 5.0});
    time.sleep(0.01)
    logger.log({"task_type": "A", "duration": 1.1});
    time.sleep(0.01)
    logger.log({"task_type": "A", "duration": 10.0});
    time.sleep(0.01)
    logger.log({"task_type": "C", "duration": 20.0})
    lines = read_log_file(log_path)
    assert 1.0 not in [float(d['duration']) for d in lines]


def test_group_metric_fallback_on_none_columns(log_dir: Path):
    """Тестирует fallback 'by_group_metric' на FIFO, если колонки = None."""
    log_path = log_dir / "group_fallback_none.csv"
    logger = PLogger(log_path=log_path, header=["msg"], max_entries=2, rotation_strategy='by_group_metric',
                     group_column=None, metric_column=None)
    logger.log({"msg": "a"});
    time.sleep(0.01)
    logger.log({"msg": "b"});
    time.sleep(0.01)
    logger.log({"msg": "c"})
    lines = read_log_file(log_path)
    assert [line['msg'] for line in lines] == ['b', 'c']


def test_group_metric_fallback_on_invalid_columns(log_dir: Path):
    """Тестирует fallback 'by_group_metric' на FIFO, если колонки не в header."""
    log_path = log_dir / "group_fallback_invalid.csv"
    logger = PLogger(log_path=log_path, header=["msg"], max_entries=2, rotation_strategy='by_group_metric',
                     group_column="invalid", metric_column="invalid")
    logger.log({"msg": "a"});
    time.sleep(0.01)
    logger.log({"msg": "b"});
    time.sleep(0.01)
    logger.log({"msg": "c"})
    lines = read_log_file(log_path)
    assert [line['msg'] for line in lines] == ['b', 'c']


def test_group_metric_rotation_single_item_group_fallback(log_dir: Path):
    """Тестирует 'by_group_metric' когда в самой большой группе 1 элемент."""
    log_path = log_dir / "group_single_item.csv"
    logger = PLogger(log_path=log_path, header=["task_type"], max_entries=2, rotation_strategy='by_group_metric',
                     group_column='task_type', metric_column="latency")  # metric_column не в header
    logger.log({"task_type": "A"});
    time.sleep(0.01)
    logger.log({"task_type": "B"});
    time.sleep(0.01)
    # Группы A и B по 1 элементу. 'A' - первая и наибольшая.
    # Добавляем C, ротация удалит самый старый элемент из группы A.
    logger.log({"task_type": "C"});
    time.sleep(0.01)
    lines = read_log_file(log_path)
    assert {line['task_type'] for line in lines} == {'B', 'C'}


def test_thread_safety(log_dir: Path):
    """Тестирует потокобезопасность логгера."""
    log_path = log_dir / "threaded.csv"
    num_threads, logs_per_thread, max_entries = 10, 10, 50
    logger = PLogger(log_path=log_path, header=["thread_id", "i"], max_entries=max_entries)

    def worker(thread_id: int):
        for i in range(logs_per_thread): logger.log({"thread_id": thread_id, "i": i})

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
    for t in threads: t.start()
    for t in threads: t.join()
    lines = read_log_file(log_path)
    assert len(lines) == max_entries
    assert len({(d['thread_id'], d['i']) for d in lines}) == max_entries


def test_log_write_error(log_dir: Path, mocker, capsys):
    """Тестирует обработку ошибки при записи в файл."""
    log_path = log_dir / "write_error.csv"
    logger = PLogger(log_path=log_path, header=["msg"], max_entries=5)

    mocker.patch('csv.writer', side_effect=IOError("Disk full"))

    logger.log({"msg": "this will fail"})

    captured = capsys.readouterr()
    assert "Ошибка при записи в лог" in captured.out


def test_read_data_from_deleted_log(log_dir: Path):
    """Тестирует ветку чтения, когда лог-файл не существует."""
    log_path = log_dir / "deleted_log.csv"
    header = ["msg"]
    logger = PLogger(log_path=log_path, header=header, max_entries=5)

    # Убедимся, что файл существует
    assert log_path.exists()

    # Удаляем его после инициализации
    log_path.unlink()
    assert not log_path.exists()

    # Вызов log() теперь должен пойти по ветке, где файл не найден
    # и будет использован self.header
    logger.log({"msg": "a"})

    # Файл должен быть создан заново с одной строкой
    lines = read_log_file(log_path)
    assert len(lines) == 1
    assert lines[0]['msg'] == 'a'


def test_validator_transforms_data(log_dir: Path):
    """Тестирует трансформацию данных пользовательским валидатором."""
    log_path = log_dir / "validator_transform.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        validated = data.copy()
        validated["duration"] = int(validated["duration"])
        validated["status"] = validated["status"].upper()
        return validated

    logger = PLogger(
        log_path=log_path,
        header=["event", "duration", "status"],
        max_entries=10,
        validator=validator,
    )

    logger.log({"event": "request", "duration": "42", "status": "ok"})

    lines = read_log_file(log_path)
    assert len(lines) == 1
    assert lines[0]["event"] == "request"
    assert lines[0]["duration"] == "42"
    assert lines[0]["status"] == "OK"


def test_validator_receives_copy_and_does_not_mutate_input(log_dir: Path):
    """Тестирует, что валидатор получает копию входных данных."""
    log_path = log_dir / "validator_copy.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        data["message"] = "transformed"
        return data

    logger = PLogger(
        log_path=log_path,
        header=["message"],
        max_entries=10,
        validator=validator,
    )
    original = {"message": "original"}

    logger.log(original)

    assert original == {"message": "original"}
    lines = read_log_file(log_path)
    assert lines[0]["message"] == "transformed"


def test_validator_filters_unknown_keys(log_dir: Path):
    """Тестирует отбрасывание ключей, отсутствующих в header."""
    log_path = log_dir / "validator_filter.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        validated = data.copy()
        validated["unknown"] = "ignored"
        return validated

    logger = PLogger(
        log_path=log_path,
        header=["message"],
        max_entries=10,
        validator=validator,
    )

    logger.log({"message": "hello"})

    with log_path.open('r', newline='', encoding='utf-8') as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["timestamp", "message"]
    assert rows[1][1] == "hello"
    assert len(rows[1]) == 2


def test_validator_non_strict_mode_logs_warning_and_writes_original(log_dir: Path, caplog):
    """Тестирует нестрогий режим: предупреждение и исходные данные."""
    log_path = log_dir / "validator_non_strict.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        data["message"] = "mutated"
        raise RuntimeError("boom")

    logger = PLogger(
        log_path=log_path,
        header=["message"],
        max_entries=10,
        validator=validator,
        strict_validation=False,
    )

    with caplog.at_level(logging.WARNING, logger="plogger"):
        logger.log({"message": "original"})

    lines = read_log_file(log_path)
    assert lines[0]["message"] == "original"
    assert any(
        record.name == "plogger"
        and record.message == "Validation failed: boom"
        for record in caplog.records
    )


def test_validator_strict_mode_raises_value_error(log_dir: Path):
    """Тестирует строгий режим: ошибка валидатора оборачивается в ValueError."""
    log_path = log_dir / "validator_strict.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        raise RuntimeError("boom")

    logger = PLogger(
        log_path=log_path,
        header=["message"],
        max_entries=10,
        validator=validator,
        strict_validation=True,
    )

    with pytest.raises(ValueError, match="Data validation failed: boom"):
        logger.log({"message": "original"})

    assert read_log_file(log_path) == []


def test_validator_strict_mode_success(log_dir: Path):
    """Тестирует успешную запись в строгом режиме валидации."""
    log_path = log_dir / "validator_strict_success.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        validated = data.copy()
        validated["value"] = validated["value"] * 2
        return validated

    logger = PLogger(
        log_path=log_path,
        header=["value"],
        max_entries=10,
        validator=validator,
        strict_validation=True,
    )

    logger.log({"value": 21})

    lines = read_log_file(log_path)
    assert lines[0]["value"] == "42"


def test_pydantic_model_integration(log_dir: Path):
    """Тестирует интеграцию PLogger с Pydantic-моделью в качестве валидатора."""
    log_path = log_dir / "pydantic_validator.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        return RequestMetric(**data).model_dump()

    logger = PLogger(
        log_path=log_path,
        header=["event", "duration", "status"],
        max_entries=10,
        validator=validator,
    )

    logger.log({"event": "request", "duration": "42", "status": "ok"})

    lines = read_log_file(log_path)
    assert lines[0]["event"] == "request"
    assert lines[0]["duration"] == "42"
    assert lines[0]["status"] == "ok"


def test_pydantic_validation_error_in_strict_mode(log_dir: Path):
    """Тестирует ошибку Pydantic-валидатора в строгом режиме."""
    log_path = log_dir / "pydantic_strict_error.csv"

    def validator(data: Dict[str, Any]) -> Dict[str, Any]:
        return RequestMetric(**data).model_dump()

    logger = PLogger(
        log_path=log_path,
        header=["event", "duration", "status"],
        max_entries=10,
        validator=validator,
        strict_validation=True,
    )

    with pytest.raises(
            ValueError,
            match="(?s)Data validation failed: .*greater than or equal",
            ):
        logger.log({"event": "request", "duration": -1, "status": "ok"})

    assert read_log_file(log_path) == []


def test_metric_rotation_with_timestamp(log_dir: Path):
    """Тестирует ротацию по метрике с ISO 8601 временными метками ('by_metric')."""
    log_path = log_dir / "metric_timestamp.csv"
    # Используем ISO 8601 временные метки в качестве latency
    logger = PLogger(
        log_path=log_path,
        header=["endpoint", "timestamp"],
        max_entries=4,
        rotation_strategy='by_metric',
        metric_column='timestamp'
    )

    # ISO 8601 timestamps, incrementing by 1 second each
    ts_now = datetime.now()
    logger.log({"endpoint": "/a", "timestamp": ts_now.isoformat()})
    time.sleep(0.1)
    logger.log({"endpoint": "/b", "timestamp": (datetime.now()).isoformat()})
    time.sleep(0.1)
    logger.log({"endpoint": "/c", "timestamp": (datetime.now()).isoformat()})
    time.sleep(0.1)
    logger.log({"endpoint": "/d", "timestamp": (datetime.now()).isoformat()})
    time.sleep(0.1)
    logger.log({"endpoint": "/e", "timestamp": (datetime.now()).isoformat()})
    lines = read_log_file(log_path)
    assert len(lines) == 4
    # All 4 entries should remain (rotation keeps closest values)
    # Verify timestamps were parsed and stored correctly
    timestamps = [d['timestamp'] for d in lines]
    # All should be valid ISO strings (properly parsed and kept)
    for ts in timestamps:
        # Each should be parseable as a date
        datetime.fromisoformat(ts)
    # Should have 4 unique timestamps (all different times were logged)
    assert len(set(timestamps)) == 4


def test_metric_rotation_with_mixed_numeric_and_timestamp(log_dir: Path):
    """Тестирует ротацию по метрике с смешанными числовыми и временными метками."""
    from datetime import timedelta
    log_path = log_dir / "metric_mixed.csv"
    logger = PLogger(
        log_path=log_path,
        header=["endpoint", "metric"],
        max_entries=3,
        rotation_strategy='by_metric',
        metric_column='metric'
    )

    # First add numeric metrics
    logger.log({"endpoint": "/a", "metric": 100})
    logger.log({"endpoint": "/b", "metric": 200})
    # Then add ISO 8601 timestamps - these should be parsed to Unix timestamps for comparison
    # but stored as original values in CSV
    ts1 = datetime.now()
    logger.log({"endpoint": "/c", "metric": ts1.isoformat()})
    time.sleep(0.01)
    ts2 = datetime.now() + timedelta(seconds=1)
    logger.log({"endpoint": "/d", "metric": ts2.isoformat()})
    lines = read_log_file(log_path)
    assert len(lines) == 3
    # All metrics should be parseable (either numeric string or ISO timestamp string)
    for d in lines:
        # _parse_metric_value should handle both types (via logger instance)
        parsed = logger._parse_metric_value(d['metric'])
        assert parsed is not None  # Should not be None for valid inputs


def test_group_metric_rotation_with_timestamp(log_dir: Path):
    """Тестирует ротацию по группе и метрике с ISO 8601 метками ('by_group_metric')."""
    from datetime import timedelta
    log_path = log_dir / "group_metric_timestamp.csv"
    logger = PLogger(log_path=log_path, header=["task_type", "duration"], max_entries=4,
                     rotation_strategy='by_group_metric', group_column='task_type', metric_column='duration')
    logger.log({"task_type": "A", "duration": 1.0});
    time.sleep(0.01)
    logger.log({"task_type": "B", "duration": 5.0});
    time.sleep(0.01)
    # Add timestamp-based metrics for group A
    ts1 = datetime.now()
    logger.log({"task_type": "A", "duration": ts1.isoformat()})
    time.sleep(0.01)
    ts2 = datetime.now() + timedelta(seconds=1)
    logger.log({"task_type": "A", "duration": ts2.isoformat()})
    lines = read_log_file(log_path)
    # Should have 4 entries (max_entries=4), with oldest timestamp removed from group A
    assert len(lines) == 4
    # Verify all durations were parsed correctly (both numeric and ISO timestamps)
    # _parse_metric_value should handle both types (via logger instance)
    for d in lines:
        parsed = logger._parse_metric_value(d['duration'])
        assert parsed is not None


def test_metric_rotation_timestamp_fallback(log_dir: Path):
    """Тестирует fallback на FIFO, если временные метки невалидны."""
    log_path = log_dir / "metric_ts_fallback.csv"
    logger = PLogger(
        log_path=log_path,
        header=["endpoint", "event_time"],
        max_entries=2,
        rotation_strategy='by_metric',
        metric_column='event_time'
    )
    # Invalid timestamp should be skipped, fallback to numeric or FIFO
    logger.log({"endpoint": "/a", "event_time": "not-a-date"})
    time.sleep(0.01)
    logger.log({"endpoint": "/b", "event_time": "also-invalid"})
    time.sleep(0.01)
    logger.log({"endpoint": "/c", "event_time": "another-bad"})
    lines = read_log_file(log_path)
    # With < 2 valid metrics, should fallback to FIFO - keep newest
    assert len(lines) == 2
    # Last two entries should be kept (FIFO fallback)
    assert lines[0]['endpoint'] == '/b'
    assert lines[1]['endpoint'] == '/c'