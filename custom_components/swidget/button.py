"""Button platform — host load timer level advance and filter reset."""

from __future__ import annotations

import aiohttp

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .controls import numbered_name
from .coordinator import SwidgetDataUpdateCoordinator
from .entity import SwidgetEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Swidget button entities (timer level advance) from a config entry."""
    coordinator: SwidgetDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    device = coordinator.device

    entities: list[ButtonEntity] = []
    host = device.assemblies.get("host")
    if host is not None:
        for component_id, component in host.components.items():
            # Skip fans: the ``timer`` tag exists on Pesna fans too
            # but with the ``{"minutes": N}`` shape — there's no
            # 1->2->3 advance concept, so the button would do nothing.
            is_fan = (
                "exhaust" in component.functions
                or "supply" in component.functions
            )
            if "timer" in component.functions and not is_fan:
                entities.append(
                    SwidgetTimerAdvanceButton(coordinator, component_id)
                )
            # Filter reset: ``filter`` isn't declared in the summary
            # functions list — it only leaks into the functions dict
            # from state (like the filter binary sensors, which gate
            # the same way). Setup runs after the entry's first
            # refresh, so filter-tracking fans have the key by now.
            if isinstance(component.functions.get("filter"), dict):
                entities.append(
                    SwidgetFilterResetButton(coordinator, component_id)
                )

    # Device-management buttons from the firmware's /api/v1/reset and
    # /local/identify endpoints. Factory reset is deliberately
    # registry-disabled: it wipes the device and should need a manual
    # enable first.
    entities.append(SwidgetRestartButton(coordinator))
    entities.append(SwidgetIdentifyButton(coordinator))
    entities.append(SwidgetFactoryResetButton(coordinator))

    async_add_entities(entities)


class SwidgetTimerAdvanceButton(SwidgetEntity, ButtonEntity):
    """Advance the host load timer to the next preset level (1 -> 2 -> 3 -> off).

    Sends ``{"up": true}`` per request_handling.md — same effect as the
    physical timer button on a 20/40/60 switch.
    """

    def __init__(
        self, coordinator: SwidgetDataUpdateCoordinator, component_id: str
    ) -> None:
        """Initialize the timer-advance button."""
        super().__init__(coordinator)
        self._attr_name = numbered_name(
            coordinator.device, "timer_advance", "Advance timer level"
        )
        self._component_id = component_id
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_host_{component_id}_timer_advance"
        )

    async def async_press(self) -> None:
        """Send the advance-level command to the device."""
        await self.coordinator.device.send_command(
            assembly="host",
            component=self._component_id,
            function="timer",
            command={"up": True},
        )
        await self.coordinator.async_request_refresh()


class SwidgetFilterResetButton(SwidgetEntity, ButtonEntity):
    """Reset the fan's filter notification.

    Sends ``{"clean": true}`` on the ``filter`` function per
    request_handling.md (the request has no response payload). Clears
    the needsCleaning/needsReplacement flags on the Panasonic unit —
    press after actually cleaning or replacing the filter. The unit
    may take a poll cycle to reflect the cleared flags.
    """

    _attr_name = "Reset filter notification"
    _attr_translation_key = "fan_filter_reset"
    _attr_icon = "mdi:air-filter"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: SwidgetDataUpdateCoordinator, component_id: str
    ) -> None:
        """Initialize the filter-reset button."""
        super().__init__(coordinator)
        self._component_id = component_id
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_host_{component_id}_filter_reset"
        )

    async def async_press(self) -> None:
        """Send the filter-clean command to the device."""
        await self.coordinator.device.send_command(
            assembly="host",
            component=self._component_id,
            function="filter",
            command={"clean": True},
        )
        await self.coordinator.async_request_refresh()


class SwidgetRestartButton(SwidgetEntity, ButtonEntity):
    """Reboot the device (``POST /api/v1/reset``)."""

    _attr_name = "Restart"
    _attr_icon = "mdi:restart"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the restart button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_restart"

    async def async_press(self) -> None:
        """Ask the device to reboot.

        A successful reboot can close the TCP connection before the
        response arrives, so a connection drop is not a failure here.
        """
        try:
            await self.coordinator.async_device_request(
                "POST", "api/v1/reset", json_payload={}
            )
        except (aiohttp.ClientConnectionError, TimeoutError):
            pass


class SwidgetIdentifyButton(SwidgetEntity, ButtonEntity):
    """Flash/identify the device (``GET /local/identify``)."""

    _attr_name = "Identify"
    _attr_icon = "mdi:crosshairs-gps"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the identify button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_identify"

    async def async_press(self) -> None:
        """Trigger the device's identify indication."""
        await self.coordinator.async_device_request("GET", "local/identify")


class SwidgetFactoryResetButton(SwidgetEntity, ButtonEntity):
    """Factory-reset the device (``DELETE /api/v1/reset``).

    Registry-disabled by default; enabling it is an explicit choice
    because there is no confirmation step for a button press.
    """

    _attr_name = "Factory reset"
    _attr_icon = "mdi:delete-forever"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the factory-reset button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_factory_reset"

    async def async_press(self) -> None:
        """Ask the device to erase its configuration."""
        try:
            await self.coordinator.async_device_request(
                "DELETE", "api/v1/reset", json_payload={}
            )
        except (aiohttp.ClientConnectionError, TimeoutError):
            pass
