# План реализации: Добавить стратегию ротации по времени (by_time)

## Фаза 1: Разработка ядра алгоритма ротации
- [ ] Task: Подготовка тестов для алгоритма ротации by_time
    - [ ] Написать падающие юнит-тесты в [test_plogger.py](file:///D:/PROJECTS/PLogger/tests/test_plogger.py) для метода ротации `by_time`
    - [ ] Проверить парсинг различных форматов ISO 8601 в тестах
    - [ ] Проверить корректность выбора индекса для удаления (самая старая дата) при неупорядоченном логе
    - [ ] Проверить сценарии отката (fallback) на FIFO при некорректных данных или отсутствии колонки
- [ ] Task: Реализация метода ротации by_time в PLogger
    - [ ] Реализовать метод `__get_index_to_discard_by_time` в [plogger.py](file:///D:/PROJECTS/PLogger/src/plogger/plogger.py)
    - [ ] Интегрировать новый метод в словарь `_rotation_strategies`
    - [ ] Запустить тесты и убедиться, что они проходят (зеленая фаза)
- [ ] Task: Conductor - User Manual Verification 'Фаза 1: Разработка ядра алгоритма ротации' (Protocol in workflow.md)

## Фаза 2: Обновление интерфейса и сквозное тестирование
- [ ] Task: Добавление поддержки timestamp_column в интерфейс PLogger
    - [ ] Написать тесты для инициализации логгера с кастомной колонкой времени
    - [ ] Добавить параметр `timestamp_column` в `__init__` класса `PLogger`
    - [ ] Реализовать сохранение и использование `timestamp_column` при ротации
    - [ ] Запустить тесты и убедиться, что они проходят
- [ ] Task: Документирование и финальная верификация
    - [ ] Обновить документацию (Google-style docstrings) для новых методов и параметров в [plogger.py](file:///D:/PROJECTS/PLogger/src/plogger/plogger.py)
    - [ ] Добавить описание стратегии `by_time` и пример использования в [README.md](file:///D:/PROJECTS/PLogger/README.md) и [README_RU.md](file:///D:/PROJECTS/PLogger/docs/README_RU.md)
    - [ ] Проверить общее покрытие тестами (должно быть >80%)
- [ ] Task: Conductor - User Manual Verification 'Фаза 2: Обновление интерфейса и сквозное тестирование' (Protocol in workflow.md)
