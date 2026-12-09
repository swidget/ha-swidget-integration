"""Text platform — string leaves in the device configuration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .config_helpers import config_payload, get_config_path
from .const import DOMAIN
from .coordinator import SwidgetDataUpdateCoordinator
from .entity import SwidgetEntity


@dataclass(frozen=True)
class _ConfigText:
    """A string leaf in ``device_config``."""

    path: tuple[str, ...]
    name: str
    uid_suffix: str
    icon: str
    max_length: int
    default_enabled: bool = False


_CONFIG_TEXTS: tuple[_ConfigText, ...] = (
    _ConfigText(
        ("l_ctrl", "name"),
        "Device name",
        "device_name",
        "mdi:rename-box",
        64,
    ),
    _ConfigText(
        ("tz", "posix"),
        "Timezone POSIX",
        "timezone_posix",
        "mdi:map-clock",
        64,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Swidget text entities from a config entry."""
    coordinator: SwidgetDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    config = (
        coordinator.device.device_config.config
        if coordinator.device.device_config
        else {}
    )

    entities: list[TextEntity] = []
    for cfg in _CONFIG_TEXTS:
        if get_config_path(config, cfg.path) is not None:
            entities.append(SwidgetConfigText(coordinator, cfg))
    async_add_entities(entities)


class SwidgetConfigText(SwidgetEntity, TextEntity):
    """Generic string ``device_config`` leaf."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        cfg: _ConfigText,
    ) -> None:
        """Initialize a generic config-text entity."""
        super().__init__(coordinator)
        self._cfg = cfg
        self._attr_name = cfg.name
        self._attr_icon = cfg.icon
        self._attr_native_max = cfg.max_length
        self._attr_entity_registry_enabled_default = cfg.default_enabled
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_{cfg.uid_suffix}"
        )

    def _config_value(self) -> str | None:
        value = get_config_path(
            self.coordinator.device.device_config.config, self._cfg.path
        )
        return value if isinstance(value, str) else None

    @property
    def available(self) -> bool:
        return super().available and self._config_value() is not None

    @property
    def native_value(self) -> str | None:
        return self._config_value()

    async def async_set_value(self, value: str) -> None:
        """Persist the string to the device config."""
        await self.coordinator.async_apply_device_config(
            config_payload(self._cfg.path, value)
        )
