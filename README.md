# PLogger: An Intelligent Logger for Preserving What Matters Most

[Русская версия README](docs/README_RU.md)

**PLogger** is a universal Python logger designed for collecting and analyzing performance metrics, experimental
results, or any other structured data. Its main feature is intelligent rotation strategies that allow you to preserve
the most unique and interesting records (outliers) while removing redundant data.

Unlike standard loggers that simply delete old entries, PLogger analyzes the data and retains those that stand out most
from the rest.

## Key Features

- **Intelligent Rotation**: Built-in strategies (`by_metric`, `by_group_metric`) to preserve the most significant data
  when the log limit is reached.
- **Data Validation**: An optional custom validator can validate or transform records before they are written.
- **Thread-Safety**: Secure logging from multiple threads without the risk of data corruption.
- **Ease of Use**: A concise API for quick integration into any project.
- **CSV Logging**: Data is stored in a universal and easily readable CSV format.
- **Zero Configuration**: Automatic creation of log directories and files.

## Installation

```bash
pip install plogger
```

*(Note: After you publish the package to PyPI)*

## Basic Usage

```python
from pathlib import Path
from plogger import PLogger

# Initialize the logger
# Retain up to 100 entries, then remove the "least interesting" based on 'latency_ms' metric
logger = PLogger(
    log_path=Path("performance_logs.csv"),
    header=["request_id", "latency_ms", "status_code"],
    max_entries=100,
    rotation_strategy='by_metric',
    metric_column='latency_ms'
)

# Log regular requests
logger.log({"request_id": "abc-123", "latency_ms": 52, "status_code": 200})
logger.log({"request_id": "def-456", "latency_ms": 55, "status_code": 200})

# ...after many entries...

# Log an unusually long request.
# Thanks to the 'by_metric' strategy, this record is highly likely
# to be preserved in the log even after rotation.
logger.log({"request_id": "xyz-789", "latency_ms": 5300, "status_code": 500})
```

## Rotation Strategies

- `fifo`: Standard "first-in, first-out" strategy. Removes the oldest entry.
- `by_metric`: Finds a pair of entries with the smallest difference in a numerical metric (`metric_column`) and removes
  the older one from that pair. Ideal for preserving outliers and unique values.
- `by_group_metric`: First finds the largest group of entries (by `group_column`), and then applies the `by_metric`
  logic within that group. Useful when you need to analyze anomalies within the context of a specific category.

## Data Validation

Pass a `validator` callable to validate or transform records before they are written. The validator receives a copy of
the input dictionary and must return a dictionary. Only keys present in `header` are written to the CSV file.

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

The `strict_validation` parameter controls error handling:

- `strict_validation=True`: a validator exception is wrapped in `ValueError` and raised to the caller.
- `strict_validation=False` (default): the exception is logged as a warning through `logging.getLogger("plogger")`,
  and the original data is written to the file.

The validator always receives `data.copy()`, so a failed validation cannot leave partial mutations in the record that is
written. PLogger does not depend on Pydantic: the example above is optional and any callable with a compatible signature
can be used.

## License

The project is distributed under the [MIT License](LICENSE).
