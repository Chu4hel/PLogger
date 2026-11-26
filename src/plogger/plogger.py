"""Универсальный модуль для логирования метрик производительности.

Этот модуль предоставляет класс `PLogger` для сбора и записи метрик
производительности в CSV файлы с поддержкой потокобезопасной записи
и настраиваемых стратегий ротации логов.
"""

import csv
import logging
import threading
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Callable


class PLogger:
    """Универсальный сервис для сбора и записи метрик производительности в один CSV файл.
    Обеспечивает потокобезопасную запись и интеллектуальную ротацию логов.
    """

    def __init__(
            self,
            log_path: Path,
            header: List[str],
            max_entries: int,
            rotation_strategy: str = 'fifo',  # 'fifo', 'by_metric', 'by_group_metric'
            metric_column: Optional[str] = None,
            group_column: Optional[str] = None,
            validator: Optional[
                Callable[[Dict[str, Any]], Dict[str, Any]]
            ] = None,
            strict_validation: bool = False
    ):
        """Инициализирует логгер для одного файла.

        Колонка `timestamp` добавляется автоматически в начало CSV и заполняется
        временем записи. Передавать её в `header` не следует.

        Args:
            log_path: Путь к файлу лога, абсолютный или относительный.
            header: Список дополнительных заголовков CSV без `timestamp`.
            max_entries: Максимальное количество записей. Нулевое значение
                отключает ротацию.
            rotation_strategy: Стратегия ротации ('fifo', 'by_metric', 'by_group_metric').
            metric_column: Имя числовой или ISO 8601 колонки для ротации по метрике.
            group_column: Имя колонки, используемой для группировки при ротации.
            validator: Вызываемый объект для валидации и трансформации данных.
                Принимает неглубокую копию словаря и возвращает словарь для записи.
            strict_validation: Если True, ошибка валидатора пробрасывается
                как ValueError. Если False, ошибка логируется, а записываются
                исходные данные.
        """
        self.log_path: Path = log_path
        self.header: List[str] = ["timestamp"] + header
        self._max_entries: int = max_entries
        self.metric_column: Optional[str] = metric_column
        self.group_column: Optional[str] = group_column
        self.validator: Optional[
            Callable[[Dict[str, Any]], Dict[str, Any]]
        ] = validator
        self.strict_validation: bool = strict_validation
        self._lock: threading.Lock = threading.Lock()

        self._rotation_strategies: Dict[str, Callable] = {
            'fifo': lambda h, lines: 0,
            'by_metric': self.__get_index_to_discard_by_metric,
            'by_group_metric': self.__get_index_to_discard_by_group_metric,
        }
        if rotation_strategy not in self._rotation_strategies:
            raise ValueError(f"Unknown rotation strategy: {rotation_strategy}")
        self._rotation_strategy: Callable = self._rotation_strategies[rotation_strategy]

        self.log_path.parent.mkdir(exist_ok=True, parents=True)
        self.__init_log_file()

    @property
    def max_entries(self) -> int:
        return self._max_entries

    @max_entries.setter
    def max_entries(self, value: int) -> None:
        with self._lock:
            self._max_entries = value

    def _parse_metric_value(self, value: str) -> Optional[float]:
        """Parse a metric value, supporting both numeric float values and ISO 8601 timestamps.

        Priority order:
        1. Try parsing as ISO 8601 date/time string -> convert to Unix timestamp (float)
        2. Try parsing as standard float (e.g., latency, status codes)
        3. If both fail, return None

        Args:
            value: The string value to parse.

        Returns:
            Числовое значение float, Unix timestamp float для ISO 8601 даты
            или None, если не удалось распарсить ни один вариант.
        """
        # 1. Try parsing as ISO 8601 date/time string
        try:
            dt = datetime.fromisoformat(value)
            return dt.timestamp()
        except (ValueError, TypeError):
            pass

        # 2. Try parsing as standard float
        try:
            return float(value)
        except (ValueError, TypeError):
            pass

        # 3. Both failed
        return None

    def log(self, data: Dict[str, Any]) -> None:
        """Записывает одну строку данных в лог.

        Args:
            data: Словарь, где ключи - это имена колонок из `header`
                (кроме 'timestamp').

        Raises:
            ValueError: Если задан `validator`, включен `strict_validation`
                и валидатор завершился с исключением.
        """
        with self._lock:
            validated_data = self.__validate(data)
            try:
                # Убираем None значения и ключи вне header
                clean_data = {
                    key: value
                    for key, value in validated_data.items()
                    if value is not None and key in self.header
                }

                header, lines = self.__read_log_data()

                # Формируем строку в правильном порядке
                new_row = [datetime.now().isoformat()]
                # Пропускаем 'timestamp' в header при сопоставлении
                for col in self.header[1:]:
                    new_row.append(str(clean_data.get(col, '')))

                lines.append(new_row)

                # Ротация
                if 0 < self.max_entries < len(lines):
                    lines = self.__rotate(lines, header)

                self.__write_log_data(self.log_path, header, lines)
            except Exception as e:
                print(f"Ошибка при записи в лог {self.log_path.name}: {e}")

    def __validate(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Применяет пользовательский валидатор к неглубокой копии данных.

        Копируются ключи верхнего уровня; вложенные изменяемые объекты остаются
        общими с исходным словарём.

        Args:
            data: Исходные данные для записи.

        Returns:
            Валидированные данные или исходные данные, если валидатор
            не задан либо завершился ошибку в нестрогом режиме.

        Raises:
            ValueError: Если валидатор завершился ошибкой и включен
                строгий режим валидации.
        """
        if self.validator is None:
            return data

        data_copy = data.copy()
        try:
            return self.validator(data_copy)
        except Exception as error:
            if self.strict_validation:
                raise ValueError(
                    f"Data validation failed: {error}"
                ) from error

            logging.getLogger("plogger").warning(
                f"Validation failed: {error}"
            )
            return data

    def __init_log_file(self) -> None:
        """Проверяет наличие файла и создает его с заголовком, если он отсутствует."""
        if not self.log_path.exists() or self.log_path.stat().st_size == 0:
            with self.log_path.open('w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow(self.header)

    def __rotate(self, lines: List[List[str]], header: List[str]) -> List[List[str]]:
        """Применяет выбранную стратегию для удаления лишних записей."""
        while len(lines) > self.max_entries:
            idx = self._rotation_strategy(header, lines)
            lines.pop(idx)
        return lines

    # --- Блок I/O ---
    def __read_log_data(self) -> tuple[List[str], List[List[str]]]:
        if self.log_path.exists() and self.log_path.stat().st_size > 0:
            with self.log_path.open('r', newline='', encoding='utf-8') as f:
                reader = csv.reader(f)
                header = next(reader, [])
                return header, list(reader)
        return self.header, []

    @staticmethod
    def __write_log_data(file_path: Path, header: List[str], lines: List[List[str]]) -> None:
        with file_path.open('w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerows(lines)

    # --- Блок алгоритмов ротации ---
    def __get_index_to_discard_by_metric(self, header: List[str], lines: List[List[str]]) -> int:
        """Находит индекс записи, метрика которой наиболее близка к соседу.

        Логика приоритетов удаления:
        1. Парсинг ISO 8601 даты в Unix timestamp или числа в float.
        2. Сортировка по значению метрики.
        3. Поиск соседней пары с минимальной разницей значений.
        4. Удаление записи с меньшим исходным индексом.

        Если колонка метрики не задана, отсутствует в header или содержит
        менее двух валидных значений, возвращается индекс 0 (FIFO fallback).
        Невалидные значения исключаются из сравнения.
        """
        if self.metric_column is None:
            return 0  # Fallback to FIFO if no metric column is specified

        try:
            m_idx = header.index(self.metric_column)
            indexed_metrics = []
            for i, line in enumerate(lines):
                try:
                    # Use _parse_metric_value to support both float and ISO 8601 timestamps
                    parsed_value = self._parse_metric_value(line[m_idx])
                    if parsed_value is not None:
                        indexed_metrics.append((parsed_value, i))
                except (ValueError, IndexError):
                    continue

            if len(indexed_metrics) < 2:
                return 0

            indexed_metrics.sort()

            min_diff = float('inf')
            target_idx = 0
            for i in range(len(indexed_metrics) - 1):
                diff = indexed_metrics[i + 1][0] - indexed_metrics[i][0]
                if diff < min_diff:
                    min_diff = diff
                    # Из пары близких значений выбираем запись с меньшим исходным индексом (более старую)
                    target_idx = min(indexed_metrics[i][1], indexed_metrics[i + 1][1])
            return target_idx

        except (ValueError, IndexError):
            return 0

    def __get_index_to_discard_by_group_metric(self, header: List[str], lines: List[List[str]]) -> int:
        """Группирует по `group_column` и ищет близкие по `metric_column` внутри самой большой группы.

        Логика приоритетов удаления:
        1. Группировка всех записей по значению в group_column.
        2. Выбор самой большой группы по количеству записей.
        3. Запуск ротации по метрике внутри выбранной группы.

        Если обязательные колонки не заданы или отсутствуют в header,
        возвращается индекс 0 (FIFO fallback). Для группы с одной записью
        удаляется её первый элемент; при равенстве размеров групп выбирается
        первая встреченная группа.
        """
        if self.group_column is None or self.metric_column is None:
            return 0  # Fallback to FIFO

        try:
            name_idx = header.index(self.group_column)
            groups = defaultdict(list)
            for i, line in enumerate(lines):
                groups[line[name_idx]].append(i)

            # Выбираем самую большую группу
            largest_group_name = max(groups, key=lambda k: len(groups[k]))
            group_indices = groups[largest_group_name]

            if len(group_indices) < 2:
                # Если в самой большой группе меньше 2х элементов, то просто удаляем самый старый из группы
                return group_indices[0]

            group_lines = [lines[i] for i in group_indices]
            sub_idx = self.__get_index_to_discard_by_metric(header, group_lines)
            return group_indices[sub_idx]

        except (ValueError, IndexError):
            return 0
