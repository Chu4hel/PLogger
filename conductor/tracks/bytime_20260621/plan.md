# План реализации: Поддержка временных метрик в стратегиях ротации по метрике

## Фаза 1: Разработка логики парсинга и юнит-тесты
- [x] Task: Разработка тестов для парсинга ISO 8601 дат в метриках
    - [x] Проверить стратегию `by_metric` с автоматической временной меткой `timestamp` в [test_plogger.py](../../../tests/test_plogger.py)
    - [x] Проверить фактическое удаление старшей ISO 8601 записи внутри группы для `by_group_metric` в [test_plogger.py](../../../tests/test_plogger.py)
- [x] Task: Реализация парсинга метрик и интеграция [a79cb44]
    - [x] Создать метод `_parse_metric_value(value: str) -> Optional[float]` в [plogger.py](../../../src/plogger/plogger.py)
    - [x] Обновить `__get_index_to_discard_by_metric` для использования парсера
    - [x] Запустить тесты: 54 passed
- [x] Task: Conductor - User Manual Verification 'Фаза 1: Разработка логики парсинга и юнит-тесты' (Protocol in workflow.md)

## Фаза 2: Документирование и финальная верификация
- [x] Task: Документирование изменений и проверка покрытия
    - [x] Обновить Google-style docstrings для парсинга и ротации в [plogger.py](../../../src/plogger/plogger.py)
    - [x] Описать ISO 8601 метрики, автоматический `timestamp` и fallback в [README.md](../../../README.md) и [README_RU.md](../../../docs/README_RU.md)
    - [x] Проверить покрытие: 99% (`poetry run pytest --cov=plogger --cov-report=term-missing`)
- [x] Task: Conductor - User Manual Verification 'Фаза 2: Документирование и финальная верификация' (Protocol in workflow.md)

Новые изменения тестов и документации не закоммичены, поэтому для них не добавлены SHA или checkpoint-маркеры.
Ручная верификация обеих фаз подтверждена пользователем 2026-11-26.
