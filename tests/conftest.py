"""Fixtures for the RDZ tests."""

from collections.abc import AsyncGenerator, Generator
from unittest.mock import patch

import pytest

from .simulator import FakeRdz


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration."""


@pytest.fixture
def expected_lingering_timers() -> bool:
    """Schedules leave a timer behind until Home Assistant is gone."""
    return True


@pytest.fixture(autouse=True)
def fast() -> Generator[None]:
    """Do not wait as long as with a real control unit."""
    base = "custom_components.rdz"
    with (
        patch(f"{base}.controller.REQUEST_TIMEOUT", 0.3),
        patch(f"{base}.controller.MESSAGE_SPACING", 0),
        patch(f"{base}.controller.RETRY_DELAY", 0.01),
        patch(f"{base}.config_flow.PAUSE_BETWEEN_ATTEMPTS", 0.01),
        patch(f"{base}.coordinator.CONFIRM_DELAY", 0.02),
        patch(f"{base}.coordinator.CONFIRM_ATTEMPTS", 3),
    ):
        yield


@pytest.fixture
def clock() -> Generator[list[float]]:
    """The clock the coordinator looks at, to be moved by hand."""
    now = [1000.0]
    with patch("custom_components.rdz.coordinator.monotonic", lambda: now[0]):
        yield now


@pytest.fixture
async def rdz(socket_enabled: None) -> AsyncGenerator[FakeRdz]:
    """A control unit to talk to."""
    device = FakeRdz()
    device.port = await device.start()
    yield device
    await device.stop()
