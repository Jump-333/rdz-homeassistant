"""The switches of the control unit."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RdzConfigEntry, RdzCoordinator
from .entity import RdzEntity
from .model import State

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class RdzSwitchDescription(SwitchEntityDescription):
    """How to read and set one switch."""

    is_on: Callable[[RdzCoordinator], bool | None]
    set_on: Callable[[RdzCoordinator, bool], Awaitable[None]]
    renewal: bool = False
    """Only where there is an air handling unit."""
    local: bool = False
    """Works also when the control unit does not answer."""


async def _async_set_renewal(coordinator: RdzCoordinator, on: bool) -> None:
    def change(state: State) -> None:
        state.renewal = on

    await coordinator.async_change(change)


async def _async_set_boost(coordinator: RdzCoordinator, on: bool) -> None:
    def change(state: State) -> None:
        state.boost = on

    await coordinator.async_change(change)


SWITCHES = (
    RdzSwitchDescription(
        key="connection",
        translation_key="connection",
        entity_category=EntityCategory.CONFIG,
        is_on=lambda coordinator: coordinator.state.connection,
        set_on=lambda coordinator, on: coordinator.async_set_connection(on),
        local=True,
    ),
    RdzSwitchDescription(
        key="power",
        translation_key="power",
        is_on=lambda coordinator: coordinator.snapshot.power(coordinator.plant.systems),
        set_on=lambda coordinator, on: coordinator.async_set_power(on),
    ),
    RdzSwitchDescription(
        key="renewal",
        translation_key="renewal",
        is_on=lambda coordinator: coordinator.state.renewal,
        set_on=_async_set_renewal,
        renewal=True,
    ),
    RdzSwitchDescription(
        key="boost",
        translation_key="boost",
        is_on=lambda coordinator: coordinator.state.boost,
        set_on=_async_set_boost,
        renewal=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RdzConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches."""
    coordinator = entry.runtime_data
    async_add_entities(
        RdzSwitch(coordinator, description)
        for description in SWITCHES
        if coordinator.plant.air_units or not description.renewal
    )


class RdzSwitch(RdzEntity, SwitchEntity):
    """A switch of the control unit."""

    entity_description: RdzSwitchDescription

    def __init__(
        self, coordinator: RdzCoordinator, description: RdzSwitchDescription
    ) -> None:
        """Set up the switch."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Whether the switch can be used."""
        return self.entity_description.local or super().available

    @property
    def is_on(self) -> bool | None:
        """Whether the switch is on."""
        return self.entity_description.is_on(self.coordinator)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on."""
        await self.entity_description.set_on(self.coordinator, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off."""
        await self.entity_description.set_on(self.coordinator, False)
