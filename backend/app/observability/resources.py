"""Process resource sampling (D13)."""

from __future__ import annotations

import psutil


class RssSampler:
    """Samples resident set size; call `sample()` at natural checkpoints (after each chunk)."""

    def __init__(self) -> None:
        self._proc = psutil.Process()
        self.start = self._proc.memory_info().rss
        self.peak = self.start

    def sample(self) -> int:
        rss = self._proc.memory_info().rss
        if rss > self.peak:
            self.peak = rss
        return rss
