"""Progress reported by OCR downloads before the job finishes."""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class DownloadProgress:
    detail: str
    completed: int
    total: int
    unit: str = ""
    speed_bps: float = 0


DownloadReporter = Callable[[DownloadProgress], None]
