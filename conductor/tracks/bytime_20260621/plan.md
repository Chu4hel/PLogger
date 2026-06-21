# План реализации: Поддержка временных меток в стратегиях ротации по метрике

## Фаза 1: Разработка логики парсинга и юнит-тесты
- [ ] Task: Разработка тестов для парсинга ISO 8601 дат в метриках
    - [ ] Написать падающие юнит-тесты в [test_plogger.py](file:///D:/PROJECTS/PLogger/tests/test_plogger.py) для стратегии `by_metric` с временной меткой в качестве `metric_column`
    - [ ] Написать падающие юнит-тесты для стратегии `by_group_metric` с группировкой по названию и ротацией по времени `timestamp` (сближение времени внутри группы)
- [ ] Task: Реализация парсинга метрик и интеграция
    - [ ] Создать приватный метод вспомогательного парсинга значений `_parse_metric_value(value: str) -> Optional[float]` в [plogger.py](file:///D:/PROJECTS/PLogger/src/plogger/plogger.py)
    - [ ] Обновить метод `__get_index_to_discard_by_metric` для использования нового хелпера парсинга
    - [ ] Запустить тесты и убедиться, что они проходят (зеленая фаза)
- [ ] Task: Conductor - User Manual Verification 'Фаза 1: Разработка логики парсинга и юнит-тесты' (Protocol in workflow.md)

## Фаза 2: Документирование и финальная верификация
- [ ] Task: Документирование изменений и проверка покрытия
    - [ ] Обновить документацию (Google-style docstrings) для обновленных методов в [plogger.py](file:///D:/PROJECTS/PLogger/src/plogger/plogger.py)
    - [ ] Добавить описание возможности использования временных меток в качестве метрики ротации в [README.md](file:///D:/PROJECTS/PLogger/README.md) и [README_RU.md](file:///D:/PROJECTS/PLogger/docs/README_RU.md)
    - [ ] Проверить общее покрытие тестами (должно быть >80%)
- [ ] Task: Conductor - User Manual Verification 'Фаза 2: Документирование и финальная верификация' (Protocol in workflow.md)
