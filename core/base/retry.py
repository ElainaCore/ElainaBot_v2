"""后台任务按连续失败次数退避，每个任务独立计时。"""


class ExponentialBackoff:
    def __init__(self, initial: float, maximum: float = 300):
        self._initial = initial
        self._maximum = max(initial, maximum)
        self._delay = initial

    def next_delay(self) -> float:
        delay = self._delay
        self._delay = min(delay * 2, self._maximum)
        return delay

    def reset(self) -> None:
        self._delay = self._initial
