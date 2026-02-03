"""
Пример использования универсального логгера PLogger.

Этот скрипт демонстрирует, как инициализировать и использовать PLogger
с различными стратегиями ротации логов.

Для запуска этого примера, убедитесь, что plogger.py находится в той же
директории или доступен в путях поиска Python.
"""
from pathlib import Path
import time
from plogger import PLogger

# --- Общая функция для демонстрации ---
def print_log_content(log_path: Path, message: str):
    """Выводит содержимое лог-файла для наглядности."""
    print(f"\n--- {message} ---")
    if log_path.exists():
        with log_path.open('r', encoding='utf-8') as f:
            print(f.read().strip())
    else:
        print("Лог-файл не найден.")


# --- Пример 1: Ротация по метрике ('by_metric') ---
def example_metric_rotation():
    """
    Демонстрирует ротацию, которая сохраняет наиболее уникальные значения
    (выбросы) и удаляет записи из "плотных" областей.
    """
    print("="*20)
    print("Пример 1: Ротация по метрике ('by_metric')")
    print("="*20)

    log_dir = Path("./temp_logs")
    log_path = log_dir / "metric_rotation_log.csv"

    # Удаляем старый лог-файл, если он существует
    if log_path.exists():
        log_path.unlink()

    # Инициализация логгера
    # Лимит: 5 записей. Стратегия: удалять самые "скучные" записи
    # по метрике 'request_time_ms'.
    logger = PLogger(
        log_path=log_path,
        header=["endpoint", "request_time_ms", "status_code"],
        max_entries=5,
        rotation_strategy='by_metric',
        metric_column='request_time_ms'
    )

    # Логируем 5 записей, создавая кластер вокруг 100-110 мс
    logger.log({"endpoint": "/api/users", "request_time_ms": 10, "status_code": 200})
    time.sleep(0.01) # для разных timestamp
    logger.log({"endpoint": "/api/users", "request_time_ms": 500, "status_code": 200})
    time.sleep(0.01)
    logger.log({"endpoint": "/api/users", "request_time_ms": 105, "status_code": 200})
    time.sleep(0.01)
    logger.log({"endpoint": "/api/users", "request_time_ms": 110, "status_code": 200})
    time.sleep(0.01)
    logger.log({"endpoint": "/api/users", "request_time_ms": 108, "status_code": 200})

    print_log_content(log_path, "Состояние лога после 5 записей:")

    # Логируем шестую запись. Она близка к 108 и 110.
    # Самая "плотная" пара - это 108 и 110.
    # Самая старая запись из этой пары (110) будет удалена.
    print("\nДобавляем новую запись (109 мс), которая вызовет ротацию...")
    logger.log({"endpoint": "/api/users", "request_time_ms": 109, "status_code": 200})

    print_log_content(log_path, "Финальное состояние лога (запись '110' должна быть удалена):")


# --- Пример 2: Ротация по группе и метрике ('by_group_metric') ---
def example_group_metric_rotation():
    """
    Демонстрирует ротацию, которая сначала находит самую большую группу,
    а затем внутри этой группы применяет ротацию по метрике.
    """
    print("\n" + "="*20)
    print("Пример 2: Ротация по группе и метрике ('by_group_metric')")
    print("="*20)

    log_dir = Path("./temp_logs")
    log_path = log_dir / "group_rotation_log.csv"

    # Удаляем старый лог-файл
    if log_path.exists():
        log_path.unlink()

    # Инициализация логгера
    # Лимит: 4 записи. Группировка по 'task_type'. Метрика 'duration'.
    logger = PLogger(
        log_path=log_path,
        header=["task_type", "duration", "processed_items"],
        max_entries=4,
        rotation_strategy='by_group_metric',
        group_column='task_type',
        metric_column='duration'
    )

    # Логируем 4 записи, где 'image_processing' - самая большая группа
    logger.log({"task_type": "image_processing", "duration": 1.2, "processed_items": 10})
    time.sleep(0.01)
    logger.log({"task_type": "send_email", "duration": 0.5, "processed_items": 1})
    time.sleep(0.01)
    logger.log({"task_type": "image_processing", "duration": 5.8, "processed_items": 50})
    time.sleep(0.01)
    logger.log({"task_type": "image_processing", "duration": 1.3, "processed_items": 12}) # близко к 1.2

    print_log_content(log_path, "Состояние лога после 4 записей (3 'image_processing', 1 'send_email'):")

    # Добавляем новую, уникальную запись.
    # Ротация должна произойти в самой большой группе ('image_processing').
    # Внутри нее самая "плотная" пара - 1.2 и 1.3.
    # Самая старая запись из этой пары (1.2) будет удалена.
    print("\nДобавляем новую запись ('database_backup'), которая вызовет ротацию...")
    logger.log({"task_type": "database_backup", "duration": 15.0, "processed_items": 1000})

    print_log_content(log_path, "Финальное состояние лога (запись с duration '1.2' должна быть удалена):")


if __name__ == "__main__":
    example_metric_rotation()
    example_group_metric_rotation()
