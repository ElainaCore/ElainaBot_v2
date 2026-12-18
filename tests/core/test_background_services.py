import asyncio

import pytest

from core.services.auto_update import AutoUpdateService
from core.services.config_watcher import ConfigWatcherService
from core.services.health_watch import HealthWatchService
from core.services.media_cleanup import MediaCleanupService
from core.services.scheduler import RestartScheduler


@pytest.mark.parametrize('factory', [
    lambda path: ConfigWatcherService(),
    lambda path: HealthWatchService(),
    lambda path: RestartScheduler(),
    lambda path: AutoUpdateService(path, None),
    lambda path: MediaCleanupService(str(path)),
])
async def test_background_service_start_is_idempotent(factory, tmp_path, monkeypatch):
    service = factory(tmp_path)
    gate = asyncio.Event()

    async def wait_for_stop(self):
        await gate.wait()

    monkeypatch.setattr(type(service), '__call__', wait_for_stop)
    service.start()
    first = service._task
    service.start()
    assert service._task is first
    gate.set()
    await first
    gate.clear()
    service.start()
    second = service._task
    assert second is not first
    service.stop()
    service.stop()
    await asyncio.gather(second, return_exceptions=True)
    assert second.cancelled()
    assert service._task is None
