# PLogger: Интеллектуальный логгер для сохранения самого важного

[English README](../README.md)

**PLogger** — это универсальный логгер для Python, созданный для сбора и анализа метрик производительности, результатов
экспериментов или любых других структурированных данных. Его главная особенность — интеллектуальные стратегии ротации,
которые позволяют сохранять наиболее уникальные и интересные записи (выбросы), удаляя при этом избыточные данные.

В отличие от стандартных логгеров, которые просто удаляют старые записи, PLogger анализирует данные и оставляет те,
которые наиболее сильно выделяются на фоне остальных.

## Ключевые особенности

- **Интеллектуальная ротация**: Встроенные стратегии (`by_metric`, `by_group_metric`) для сохранения наиболее значимых
  данных при достижении лимита лога.
- **Валидация данных**: Необязательный кастомный валидатор проверяет и трансформирует записи перед записью.
- **Таймер и оценка задач**: Опциональный API `plogger.tasks` учитывает параллельные задачи и прогнозирует длительность по истории CSV.
- **Потокобезопасность**: Операции над одним экземпляром `PLogger` защищены блокировкой.
- **Простота использования**: Лаконичный API для быстрой интеграции в любой проект.
- **Запись в CSV**: Данные сохраняются в универсальном и легко читаемом формате CSV.
- **Нулевая конфигурация**: Автоматическое создание директорий и файлов логов.

## Установка

```bash
pip install chu4hel-plogger
```

Требуется Python 3.10 или новее.

Имя для импорта в Python остаётся `plogger`.

## Базовое использование

```python
from pathlib import Path
from plogger import PLogger

# Инициализация логгера
# Сохраняем до 100 записей, затем удаляем самые "скучные" по метрике 'latency_ms'
logger = PLogger(
    log_path=Path("performance_logs.csv"),
    header=["request_id", "latency_ms", "status_code"],
    max_entries=100,
    rotation_strategy='by_metric',
    metric_column='latency_ms'
)

# Логируем обычные запросы
logger.log({"request_id": "abc-123", "latency_ms": 52, "status_code": 200})
logger.log({"request_id": "def-456", "latency_ms": 55, "status_code": 200})

# ...спустя много записей...

# Логируем аномально долгий запрос.
# Благодаря стратегии 'by_metric', эта запись с высокой вероятностью
# сохранится в логе даже после ротации.
logger.log({"request_id": "xyz-789", "latency_ms": 5300, "status_code": 500})
```

PLogger автоматически добавляет колонку `timestamp` в начало CSV и заполняет её значением
`datetime.now().isoformat()` для каждой строки. Не передавайте `timestamp` в `header` или в данные метода `log()`.
Пример выше создаёт CSV со следующим заголовком:

```text
timestamp,request_id,latency_ms,status_code
```

Для собственной метрики времени события используйте отдельную колонку, например `event_time`.

## Стратегии ротации

Ротация выполняется только при положительном `max_entries`, когда число строк превышает лимит. Значение
`max_entries=0` отключает ротацию.

- `fifo`: Удаляет строку с наименьшим индексом, то есть самую старую добавленную запись.
- `by_metric`: После сортировки по `metric_column` находит соседние значения с минимальной разницей и удаляет из пары
  строку с меньшим индексом. Метрикой может быть число или timestamp ISO 8601; сначала выполняется попытка распарсить
  дату. Невалидные значения игнорируются. Если колонка метрики отсутствует или валидных значений меньше двух,
  удаляется самая старая строка.
- `by_group_metric`: Выбирает самую большую группу по `group_column` и применяет `by_metric` внутри неё. Если обязательные
  колонки отсутствуют, удаляется самая старая строка всего лога. Если сравнение метрик внутри выбранной группы
  невозможно, удаляется самая старая строка этой группы.

«Самая старая запись» определяется порядком добавления в CSV, а не значением временной метрики. Подробные правила
описаны в [приоритетах и алгоритме ротации](./ROTATION_PRIORITIES_RU.md).

## Валидация данных

Передайте вызываемый объект `validator`, чтобы проверять или трансформировать записи перед записью. Валидатор
получает неглубокую копию входного словаря и должен вернуть словарь. В CSV записываются только настроенные колонки
данных; `timestamp` создаёт PLogger.

```python
from pathlib import Path

from pydantic import BaseModel

from plogger import PLogger


class RequestMetric(BaseModel):
    request_id: str
    latency_ms: float
    status_code: int


def validate_request(data: dict) -> dict:
    return RequestMetric(**data).model_dump()


logger = PLogger(
    log_path=Path("performance_logs.csv"),
    header=["request_id", "latency_ms", "status_code"],
    max_entries=100,
    validator=validate_request,
    strict_validation=True,
)

logger.log({"request_id": "abc-123", "latency_ms": "52.5", "status_code": 200})
```

Параметр `strict_validation` управляет обработкой ошибок:

- `strict_validation=True`: исключение валидатора оборачивается в `ValueError` и пробрасывается вызывающему коду.
- `strict_validation=False` (по умолчанию): исключение записывается как предупреждение через
  `logging.getLogger("plogger")`, а в файл сохраняются исходные данные.

`data.copy()` изолирует изменение ключей верхнего уровня, выполненное валидатором. Вложенные изменяемые объекты остаются
общими, поэтому валидатор не должен изменять их на месте, если такой побочный эффект недопустим. PLogger не зависит от
Pydantic: пример выше необязателен, можно использовать любой вызываемый объект с совместимой сигнатурой.

## Управление задачами и оценка длительности

Опциональный модуль `plogger.tasks` управляет таймерами задач, сохраняет завершённые длительности через `PLogger` и
прогнозирует похожую будущую работу. Несколько задач и несколько процессов могут безопасно использовать один каталог
благодаря файловой блокировке.

```python
from pathlib import Path

from plogger.tasks import TaskManager

tasks = TaskManager(Path(".task-history"), retention_limit=1000)

estimate = tasks.estimate("build")
active = tasks.start("build")
print(tasks.status(active.task_id).elapsed_seconds)
completed = tasks.stop(active.task_id)

for current in tasks.list_active():
    print(current.task_id, current.task_type)

with tasks.timing("review"):
    perform_review()
```

`start()` возвращает только активную задачу; прогноз отдельно запрашивается через `estimate()`. При нескольких активных
задачах `status()` и `stop()` требуют `task_id`. Если внутри `timing()` возникает исключение, задача отменяется, а её
длительность не записывается.

Оценка учитывает точное совпадение `task_type` и возвращает медиану, минимум, максимум, среднее, p90, выборочное
стандартное отклонение, количество измерений и статус готовности. Медиана является основным ориентиром, а `max_seconds`
описывает только наибольшую длительность среди сохранённых записей и не гарантирует верхнюю границу. По умолчанию для
каждого типа сохраняется не более 1000 последних записей.

[examples/task_estimator.py](../examples/task_estimator.py) — CLI-адаптер над этим модулем:

```bash
poetry run python examples/task_estimator.py start "build"
poetry run python examples/task_estimator.py list
poetry run python examples/task_estimator.py status --task-id TASK_ID
poetry run python examples/task_estimator.py stop --task-id TASK_ID
poetry run python examples/task_estimator.py --json estimate "build"
poetry run python examples/task_estimator.py --retention 500 start "review"
```

Глобальную опцию `--data-dir PATH` указывайте перед подкомандой, чтобы разделять проекты.

## Документация

- [Руководство по участию в проекте](./CONTRIBUTING_RU.md)
- [Кодекс поведения](./CODE_OF_CONDUCT_RU.md)
- [Приоритеты и алгоритм ротации](./ROTATION_PRIORITIES_RU.md)

## Лицензия

Проект распространяется под лицензией [MIT](../LICENSE).
