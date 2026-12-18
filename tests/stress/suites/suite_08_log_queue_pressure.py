"""Suite 08: Log Queue Pressure Test

Tests LogService queue behavior under high write volume.
Measures: queue growth, QueueFull drops, flush throughput.
"""

import asyncio
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from core.storage.log import LogService
from tests.stress.config import StressTestConfig
from tests.stress.suites.base import BaseStressTest


class LogQueuePressureTest(BaseStressTest):
    """Test log queue backpressure with configurable queue sizes."""

    @property
    def suite_name(self):
        return 'log_queue_pressure'

    async def setup(self, config: StressTestConfig) -> None:
        self._queue_sizes = config.overrides.get('queue_sizes', [100, 500, 1000, 10000])
        self._write_rate = config.rate_per_second
        self._dur_per = config.overrides.get('duration_per_size', 15)

    async def run_phase(self, config: StressTestConfig) -> None:
        interval = 1 / self._write_rate if self._write_rate > 0 else 0
        with tempfile.TemporaryDirectory(prefix='elaina-log-stress-') as root:
            for qsize in self._queue_sizes:
                if self._stop_event.is_set():
                    break
                print(f'    Queue size: {qsize} ...')
                logs = LogService(root, str(qsize), insert_interval=config.overrides.get('flush_interval', 1))
                queue = logs._queues['message']
                queue.maxsize = qsize
                attempts = dropped = peak = 0
                await logs.start()
                try:
                    end = time.perf_counter() + self._dur_per
                    while time.perf_counter() < end and not self._stop_event.is_set():
                        data = {
                            'message_id': f'msg_{attempts}',
                            'user_id': f'user_{attempts % 1000:04d}',
                            'group_id': 'group_001',
                            'content': 'test message',
                            'direction': 'receive',
                        }
                        start = time.perf_counter()
                        ok = logs.add_sync('message', data)
                        self.record_latency(time.perf_counter() - start)
                        self.record_event(ok)
                        attempts += 1
                        dropped += not ok
                        peak = max(peak, queue.qsize())
                        # Windows 低分辨率定时器可能提前唤醒，按实际间隔限速。
                        await asyncio.sleep(interval)
                        while (remaining := start + interval - time.perf_counter()) > 0:
                            await asyncio.sleep(remaining)
                finally:
                    await logs.shutdown()
                saved = 0
                for path in Path(logs._base_dir).glob('*/message.db'):
                    with closing(sqlite3.connect(path)) as db:
                        saved += db.execute('SELECT COUNT(*) FROM log').fetchone()[0]
                if saved != attempts - dropped:
                    raise AssertionError(f'Queue {qsize} persisted {saved} of {attempts - dropped} accepted records')
                print(f'      attempts={attempts} dropped={dropped} saved={saved} queue_peak={peak}')
                self._result.custom_metrics[f'qsize_{qsize}'] = {
                    'add_count': attempts, 'drop_count': dropped, 'queue_peak': peak,
                }

    async def teardown(self) -> None:
        pass
