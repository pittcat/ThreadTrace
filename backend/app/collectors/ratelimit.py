"""按主机令牌桶限速（WP-05）。lore.kernel.org 等公共服务必须礼貌访问。

AR-09 铁律：限速按 host 而非按子源——多个子源共享同一 host 时聚合速率
不得超标。shared() 注册表保证进程内同 host 共用一个限速器实例。
回填/批量场景用更低速率（backfill=True 的调用方自行传入更小 rate）。
"""
import threading
import time


class HostRateLimiter:
    """每主机最小请求间隔。默认 2s/请求，可配置。

    429/5xx 退避：note_failure() 后临时把间隔乘 4，随成功 note_success 恢复。
    """

    def __init__(self, min_interval: float = 2.0):
        self.min_interval = min_interval
        self._base_interval = min_interval
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()
        self.wait_events: list[dict] = []  # IT-06/UT-04 证据：等待记录

    def wait(self, host: str) -> None:
        with self._lock:
            now = time.monotonic()
            last = self._last.get(host, 0.0)
            delay = self.min_interval - (now - last)
            if delay > 0:
                self.wait_events.append({"host": host, "waited": round(delay, 3),
                                         "at": time.time()})
                time.sleep(delay)
            self._last[host] = time.monotonic()

    def note_failure(self, host: str) -> None:
        """429/5xx 自动退避（AR-09）：间隔 ×4，封顶 30s。"""
        with self._lock:
            self.min_interval = min(self.min_interval * 4, 30.0)

    def note_success(self, host: str) -> None:
        with self._lock:
            self.min_interval = self._base_interval


_registry: dict[tuple[str, float], HostRateLimiter] = {}
_registry_lock = threading.Lock()


def shared(backfill: bool = False) -> HostRateLimiter:
    """进程内共享限速器。backfill=True 用更低速率（AR-09 回填突发防护）。"""
    rate = 6.0 if backfill else 2.0
    key = ("shared", rate)
    with _registry_lock:
        if key not in _registry:
            _registry[key] = HostRateLimiter(min_interval=rate)
        return _registry[key]
