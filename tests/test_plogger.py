# tests/test_plogger.py
import csv
import threading
import time
from pathlib import Path
from typing import List, Dict, Any

import pytest
from plogger import PLogger


@pytest.fixture
def log_dir(tmp_path: Path) -> Path:
    """Создает временную директорию для логов."""
    return tmp_path / "test_logs"


def read_log_file(log_path: Path) -> List[Dict[str, Any]]:
    """Читает CSV лог-файл и возвращает список словарей."""
    if not log_path.exists() or log_path.stat().st_size == 0:
        return []
    with log_path.open('r', newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        try:
            return list(reader)
        except StopIteration:
            return []


def test_initialization(log_dir: Path):
    """Тестирует создание логгера, файла и заголовка."""
    log_path = log_dir / "init_test.csv"
    header = ["event", "duration"]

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
    assert lines[0]["message"] == "hello"
    assert lines[0]["code"] == "100"
    assert lines[1]["message"] == "world"
    assert lines[1]["code"] == ""  # None должен стать пустой строкой
    assert "extra" not in lines[1]
    assert lines[2]["message"] == "test"
    assert lines[2]["code"] == ""  # Отсутствующее поле


def test_fifo_rotation(log_dir: Path):
    """Тестирует FIFO стратегию ротации."""
    log_path = log_dir / "fifo.csv"
    logger = PLogger(log_path=log_path, header=["value"], max_entries=3, rotation_strategy='fifo')

    logger.log({"value": 1})
    time.sleep(0.01)
    logger.log({"value": 2})
    time.sleep(0.01)
    logger.log({"value": 3})
    time.sleep(0.01)
    lines = read_log_file(log_path)
    assert [d['value'] for d in lines] == ["1", "2", "3"]

    logger.log({"value": 4})  # Вызываем ротацию
    lines = read_log_file(log_path)
    assert len(lines) == 3
    assert [d['value'] for d in lines] == ["2", "3", "4"]  # "1" должна быть удалена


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

    lines = read_log_file(log_path)
    assert [d['latency'] for d in lines] == ["10", "100", "105", "110"]

    # Добавляем 106. Ближайшие соседи - 105 и 110. Разница 5 и 4.
    # Новая пара с минимальной разницей - 105 и 106 (разница 1).
    # Удаляем более старую запись из пары: '105'.
    logger.log({"endpoint": "/e", "latency": 106})
    lines = read_log_file(log_path)
    assert len(lines) == 4
    assert "105" not in [d['latency'] for d in lines]
    assert sorted([float(d['latency']) for d in lines]) == [10.0, 100.0, 106.0, 110.0]


def test_metric_rotation_fallback_fifo(log_dir: Path):
    """Тестирует fallback-сценарии для 'by_metric', которые должны вести себя как FIFO."""
    log_path = log_dir / "metric_fallback_fifo.csv"
    logger = PLogger(
        log_path=log_path,
        header=["msg", "latency"],
        max_entries=2,
        rotation_strategy='by_metric',
        metric_column=None  # Отсутствие metric_column
    )

    logger.log({"msg": "a", "latency": 10})
    time.sleep(0.01)
    logger.log({"msg": "b", "latency": 20})
    time.sleep(0.01)
    logger.log({"msg": "c", "latency": 30})

    lines = read_log_file(log_path)
    assert len(lines) == 2
    assert lines[0]['msg'] == 'b'
    assert lines[1]['msg'] == 'c'


def test_metric_rotation_mixed_values_behavior(log_dir: Path):
    """Тестирует поведение 'by_metric' со смешанными (валидными и невалидными) значениями."""
    log_path = log_dir / "metric_mixed_values.csv"
    logger = PLogger(
        log_path=log_path,
        header=["msg", "latency"],
        max_entries=2,
        rotation_strategy='by_metric',
        metric_column="latency"
    )
    logger.log({"msg": "a", "latency": "ten"})  # Невалидное
    time.sleep(0.01)
    logger.log({"msg": "b", "latency": 20})  # Валидное
    time.sleep(0.01)

    # Лог сейчас: [("a", "ten"), ("b", 20)]
    # Добавляем ("c", 30). Ротация...
    # Внутренний список метрик будет [(20.0, 1)].
    # После добавления "c": [(20.0, 1), (30.0, 2)].
    # Разница между 20 и 30 = 10. Удаляется более старый из пары: 'b' (индекс 1).
    logger.log({"msg": "c", "latency": 30})

    lines = read_log_file(log_path)
    assert len(lines) == 2
    # 'b' должен быть удален, 'a' и 'c' остаются
    final_msgs = {line['msg'] for line in lines}
    assert final_msgs == {'a', 'c'}


def test_metric_rotation_single_valid_metric(log_dir: Path):
    """Тестирует 'by_metric', когда для сравнения есть только одна валидная метрика (покрытие строки 148)."""
    log_path = log_dir / "metric_single_valid.csv"
    logger = PLogger(
        log_path=log_path,
        header=["msg", "latency"],
        max_entries=2,
        rotation_strategy='by_metric',
        metric_column='latency'
    )
    logger.log({"msg": "a", "latency": 10})
    time.sleep(0.01)
    logger.log({"msg": "b", "latency": "twenty"})  # Невалидная метрика
    time.sleep(0.01)

    # Лог: [("a", 10), ("b", "twenty")]. 
    # Внутренний список метрик: [(10.0, 0)] -> len < 2
    # Ротация должна сработать как FIFO
    logger.log({"msg": "c", "latency": 30})

    lines = read_log_file(log_path)
    assert len(lines) == 2
    assert lines[0]['msg'] == 'b'
    assert lines[1]['msg'] == 'c'


def test_group_metric_rotation(log_dir: Path):
    """Тестирует ротацию по группе и метрике ('by_group_metric')."""
    log_path = log_dir / "group_metric.csv"
    logger = PLogger(
        log_path=log_path,
        header=["task_type", "duration"],
        max_entries=4,
        rotation_strategy='by_group_metric',
        group_column='task_type',
        metric_column='duration'
    )
    logger.log({"task_type": "A", "duration": 1.0})
    time.sleep(0.01)
    logger.log({"task_type": "B", "duration": 5.0})
    time.sleep(0.01)
    logger.log({"task_type": "A", "duration": 1.1})
    time.sleep(0.01)
    logger.log({"task_type": "A", "duration": 10.0})

    logger.log({"task_type": "C", "duration": 20.0})
    lines = read_log_file(log_path)
    assert len(lines) == 4
    durations = [float(d['duration']) for d in lines]
    assert 1.0 not in durations
    assert sorted(durations) == [1.1, 5.0, 10.0, 20.0]


def test_group_metric_rotation_largest_group_with_one_element(log_dir: Path):
    """Тестирует ротацию в самой большой группе с одним элементом."""
    log_path = log_dir / "group_metric_single.csv"
    logger = PLogger(log_path=log_path, header=["task_type", "duration"], max_entries=3,
                     rotation_strategy='by_group_metric', group_column='task_type', metric_column='duration')
    logger.log({"task_type": "A", "duration": 1.0})
    time.sleep(0.01)
    logger.log({"task_type": "B", "duration": 2.0})
    time.sleep(0.01)
    logger.log({"task_type": "C", "duration": 3.0})
    logger.log({"task_type": "D", "duration": 4.0})
    lines = read_log_file(log_path)
    assert len(lines) == 3
    assert "A" not in [d['task_type'] for d in lines]


@pytest.mark.parametrize("group_col, metric_col", [
    (None, "duration"), ("task_type", None), ("invalid_group", "duration")
])
def test_group_metric_fallback(log_dir: Path, group_col, metric_col):
    """Тестирует fallback для 'by_group_metric' (должна вести себя как FIFO)."""
    log_path = log_dir / f"group_fallback_{group_col}_{metric_col}.csv"
    logger = PLogger(log_path=log_path, header=["task_type", "duration"], max_entries=2,
                     rotation_strategy='by_group_metric', group_column=group_col, metric_column=metric_col)
    logger.log({"task_type": "a", "duration": 1})
    time.sleep(0.01)
    logger.log({"task_type": "b", "duration": 2})
    logger.log({"task_type": "c", "duration": 3})
    lines = read_log_file(log_path)
    assert len(lines) == 2
    assert lines[0]['task_type'] == 'b'
    assert lines[1]['task_type'] == 'c'


def test_group_metric_empty_groups_coverage(log_dir: Path):
    """Покрытие для ветки 'if not groups' в 'by_group_metric' (строка 176)."""
    log_path = log_dir / "empty_groups.csv"
    logger = PLogger(log_path=log_path, header=["task"], max_entries=1)
    # Вызываем приватный метод с пустым списком строк
    res_idx = logger._PLogger__get_index_to_discard_by_group_metric(["task"], [])
    assert res_idx == 0


def test_thread_safety(log_dir: Path):
    """Тестирует потокобезопасность логгера."""
    log_path = log_dir / "threaded.csv"
    num_threads = 10
    logs_per_thread = 10
    max_entries = 50
    logger = PLogger(log_path=log_path, header=["thread_id", "i"], max_entries=max_entries)

    def worker(thread_id: int):
        for i in range(logs_per_thread):
            logger.log({"thread_id": thread_id, "i": i})

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = read_log_file(log_path)
    assert len(lines) == max_entries
    unique_entries = {(d['thread_id'], d['i']) for d in lines}
    assert len(unique_entries) == max_entries


def test_log_write_error(log_dir: Path, mocker, capsys):
    """Тестирует обработку ошибки при записи в файл (строки 96-97)."""
    log_path = log_dir / "write_error.csv"
    logger = PLogger(log_path=log_path, header=["msg"], max_entries=5)

    mocker.patch('csv.writer', side_effect=IOError("Disk full"))

    logger.log({"msg": "this will fail"})

    captured = capsys.readouterr()
    assert "Ошибка при записи в лог" in captured.out
    assert "Disk full" in captured.out


def test_read_from_header_only_file(log_dir: Path):
    """Тестирует чтение из файла, где есть только заголовок (строки 121-123)."""
    log_path = log_dir / "header_only.csv"
    header = ["id", "val"]
    log_dir.mkdir(parents=True, exist_ok=True)  # FIX: Create directory before writing
    with log_path.open('w', newline='') as f:
        csv.writer(f).writerow(["timestamp"] + header)

    # Теперь логируем в этот файл. __read_log_data столкнется с StopIteration
    logger = PLogger(log_path=log_path, header=header, max_entries=5)
    logger.log({'id': 1, 'val': 'a'})

    lines = read_log_file(log_path)
    assert len(lines) == 1
    assert lines[0]['id'] == '1'
