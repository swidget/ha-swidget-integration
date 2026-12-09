"""Sensor platform — diagnostic structure sensors plus insert measurements."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    CONCENTRATION_PARTS_PER_BILLION,
    CONCENTRATION_PARTS_PER_MILLION,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfLength,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .config_helpers import get_config_path
from .const import (
    BALANCEDHOME_ELITE_FAN_MODEL_CODES,
    DOMAIN,
    ELITE_FAN_MODEL_CODES,
)
from .coordinator import SwidgetDataUpdateCoordinator
from .entity import SwidgetEntity

# ERV firmware reports a sensor it cannot currently answer as an
# all-bits-set byte. That covers both a sensor the model doesn't carry
# and the ERV being off/standby (both temperature fields plus outdoor
# humidity go to 127/absent when the appliance stops answering).
# Depending on the field's signedness it arrives as 127 (0x7F) or 255
# (0xFF), and neither is a physical temperature or humidity reading.
# Bench-verified on an IB150 Elite Plus (code 8040). Displaying the
# sentinel as 127 °C / 255 % would both lie on the dashboard and
# pollute long-term statistics.
NO_READING_SENTINELS: frozenset[int] = frozenset({127, 255})


@dataclass(frozen=True, kw_only=True)
class SwidgetInsertSensorDescription(SensorEntityDescription):
    """Description for a sensor that reads a single field of an insert function.

    ``function`` is the function tag in ``component.functions`` (e.g.
    ``"temperature"``); ``field`` is the key inside that function's
    datapoint dict (e.g. ``"now"``). Adding a new measurement here is
    almost always a one-entry tuple addition below.
    """

    function: str
    field: str = "now"


@dataclass(frozen=True, kw_only=True)
class SwidgetHostSensorDescription(SensorEntityDescription):
    """Description for a sensor reading a host-component function.

    Mirrors ``SwidgetInsertSensorDescription`` but targets host-side
    functions (the fan-only ``mode``/``status``/``speed``/``indoors``/
    ``outdoors``/``boost``/``dutyCycle``/``error`` set). ``field`` is
    optional — when the function value is a bare scalar (e.g. ``mode``
    is reported as ``"continuous"`` directly), set ``field=None``.
    """

    function: str
    field: str | None = "now"
    # What to report when the underlying field is absent. Several fan
    # fields are firmware-omitted when "nothing is happening"
    # (``boost.minutes`` only while a boost timer runs, the entire
    # ``timer`` object only while a fan timer is armed, ``error.code``
    # only while there is an error). Setting a default here lets the
    # entity surface a meaningful resting value instead of "Unknown".
    default_value: float | int | str | None = None
    # Wire values that aren't measurements: the sensor goes Unavailable
    # while one is reported. The ERV airflow datapoints use CFM 255 as
    # a "recirculating" sentinel — displaying it as 255 CFM would both
    # lie on the dashboard and pollute long-term statistics, and
    # Unavailable (vs Unknown) conveys that the reading cannot exist
    # in the unit's current mode. ERV temperature and humidity sensors
    # use the same all-bits-set convention for "no reading" (see
    # NO_READING_SENTINELS).
    sentinel_values: frozenset[int] = frozenset()
    # Synthetic value to report while the ERV is off. Firmware keeps
    # the last mode/speed string in the datapoint even though the unit
    # isn't running, so the raw reading is stale; the mode/speed selects
    # already mask it as "standby"/"off" (see select.py's
    # _fan_in_standby) and the sensors should agree.
    standby_value: str | None = None
    # Attached-unit model codes (summary ``code``) that declare the
    # function in their summary but don't actually carry the sensor —
    # the entity is skipped rather than created permanently
    # Unavailable.
    not_model_codes: frozenset[str] = frozenset()


# Catalogue of insert measurement sensors. New sensors usually require
# only an entry in this tuple — the generic SwidgetInsertSensor below
# handles the lookup, error gating, and unique_id wiring.
INSERT_SENSOR_DESCRIPTIONS: tuple[SwidgetInsertSensorDescription, ...] = (
    SwidgetInsertSensorDescription(
        key="temperature",
        function="temperature",
        name="Temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
    ),
    SwidgetInsertSensorDescription(
        key="humidity",
        function="humidity",
        name="Humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
    ),
    # AIR QUALITY insert — ``aq`` component carries iaq/eco2/tvoc; the
    # companion ``pressure`` component carries ``bp``. The IAQ index is
    # the Bosch BSEC scale (0–500), which doesn't quite match HA's AQI
    # device class semantics, so we leave its device_class unset.
    SwidgetInsertSensorDescription(
        key="iaq",
        function="iaq",
        name="Air quality index",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SwidgetInsertSensorDescription(
        key="eco2",
        function="eco2",
        name="Equivalent CO2",
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=CONCENTRATION_PARTS_PER_MILLION,
    ),
    SwidgetInsertSensorDescription(
        key="tvoc",
        function="tvoc",
        name="TVOC",
        device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=CONCENTRATION_PARTS_PER_BILLION,
    ),
    SwidgetInsertSensorDescription(
        key="pressure",
        function="bp",
        name="Pressure",
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.HPA,
        suggested_display_precision=1,
    ),
    # CO2 / PM inserts use ``conc`` rather than ``now`` for the primary
    # reading. Each also reports a ``qual`` integer grade — not surfaced
    # as a separate entity for now to keep the sensor count manageable.
    SwidgetInsertSensorDescription(
        key="co2",
        function="co2",
        field="conc",
        name="CO2",
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=CONCENTRATION_PARTS_PER_MILLION,
    ),
    SwidgetInsertSensorDescription(
        key="pm1_0",
        function="pm1_0",
        field="conc",
        name="PM1.0",
        device_class=SensorDeviceClass.PM1,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    ),
    SwidgetInsertSensorDescription(
        key="pm2_5",
        function="pm2_5",
        field="conc",
        name="PM2.5",
        device_class=SensorDeviceClass.PM25,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    ),
    SwidgetInsertSensorDescription(
        key="pm10",
        function="pm10",
        field="conc",
        name="PM10",
        device_class=SensorDeviceClass.PM10,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    ),
    # Distance / proximity insert. ``distance`` is only emitted while
    # ``detected`` is true, so the sensor will show "Unknown" between
    # detections — the binary sensor for ``detected`` is the right
    # signal for "is something there".
    SwidgetInsertSensorDescription(
        key="distance",
        function="proximity",
        field="distance",
        name="Distance",
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
    ),
)


# Host-side fan sensors. Each entry materialises only when the function
# tag appears in the host component's summary, so non-fan hosts don't
# get any of these. ``field=None`` denotes a function whose datapoint
# is a bare scalar (``mode``/``status``/``speed``).
HOST_FAN_SENSOR_DESCRIPTIONS: tuple[SwidgetHostSensorDescription, ...] = (
    SwidgetHostSensorDescription(
        key="fan_mode",
        function="mode",
        field=None,
        name="Mode",
        standby_value="standby",
    ),
    SwidgetHostSensorDescription(
        key="fan_status",
        function="status",
        field=None,
        name="Status",
        device_class=SensorDeviceClass.ENUM,
        # The complete vocabulary from PensaComms::getFanStatus (the
        # IB-series set; the FV-15 Plus reports the normal/int/limit
        # subset with the same strings, so one options list covers all
        # models). "unknown" is the firmware's own fallback for an
        # undocumented wire status; "not supported" is returned by
        # models without status reporting.
        options=[
            "normal",
            "defrost",
            "boost",
            "humidity",
            "auto",
            "int",
            "limit",
            "balancing",
            "unknown",
            "not supported",
        ],
    ),
    SwidgetHostSensorDescription(
        key="fan_speed",
        function="speed",
        field=None,
        name="Speed",
        standby_value="off",
    ),
    SwidgetHostSensorDescription(
        key="fan_error",
        function="error",
        field="code",
        name="Error",
        entity_category=EntityCategory.DIAGNOSTIC,
        default_value="OK",
    ),
    SwidgetHostSensorDescription(
        key="exhaust_cfm",
        function="exhaust",
        field="cfm",
        name="Exhaust CFM",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_FEET_PER_MINUTE,
        # 255 = "recirculating" (ERV), not an airflow reading.
        sentinel_values=frozenset({255}),
    ),
    SwidgetHostSensorDescription(
        key="supply_cfm",
        function="supply",
        field="cfm",
        name="Supply CFM",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_FEET_PER_MINUTE,
        # 255 = "recirculating" (ERV), not an airflow reading.
        sentinel_values=frozenset({255}),
    ),
    SwidgetHostSensorDescription(
        key="indoor_temperature",
        function="indoors",
        field="temperature",
        name="Indoor temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        sentinel_values=NO_READING_SENTINELS,
        # The BalancedHome Elite declares ``indoors`` but carries only
        # the outdoor temperature sensor.
        not_model_codes=BALANCEDHOME_ELITE_FAN_MODEL_CODES,
    ),
    SwidgetHostSensorDescription(
        key="indoor_humidity",
        function="indoors",
        field="humidity",
        name="Indoor humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        sentinel_values=NO_READING_SENTINELS,
        # Only the Elite Plus ERVs carry humidity sensors.
        not_model_codes=ELITE_FAN_MODEL_CODES,
    ),
    SwidgetHostSensorDescription(
        key="outdoor_temperature",
        function="outdoors",
        field="temperature",
        name="Outdoor temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        sentinel_values=NO_READING_SENTINELS,
    ),
    SwidgetHostSensorDescription(
        key="outdoor_humidity",
        function="outdoors",
        field="humidity",
        name="Outdoor humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        sentinel_values=NO_READING_SENTINELS,
        # Only the Elite Plus ERVs carry humidity sensors.
        not_model_codes=ELITE_FAN_MODEL_CODES,
    ),
    SwidgetHostSensorDescription(
        key="duty_cycle",
        function="dutyCycle",
        field="minutes",
        name="Duty cycle",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES,
    ),
    SwidgetHostSensorDescription(
        key="fan_timer_remaining",
        function="timer",
        field="minutes",
        name="Speed override remaining",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        default_value=0,
    ),
    SwidgetHostSensorDescription(
        key="boost_remaining",
        function="boost",
        field="minutes",
        name="Boost remaining",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        default_value=0,
    ),
    SwidgetHostSensorDescription(
        key="boost_mode",
        function="boost",
        field="mode",
        name="Boost mode",
    ),
    SwidgetHostSensorDescription(
        key="balancing_offset",
        function="balancing",
        field="offset",
        name="Balancing offset",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SwidgetHostSensorDescription(
        key="balancing_state",
        function="balancing",
        field="state",
        name="Mesh Balance State",
        device_class=SensorDeviceClass.ENUM,
        options=["off", "unbalanced", "balanced"],
    ),
)


# Host-side power sensors. Materialise per host component that declares
# the ``power`` function — that's the firmware's signal that the
# component has current monitoring (a duplex outlet's measurement-only
# socket also declares ``power`` even though it has no toggle).
HOST_POWER_SENSOR_DESCRIPTIONS: tuple[SwidgetHostSensorDescription, ...] = (
    SwidgetHostSensorDescription(
        key="power_current",
        function="power",
        field="current",
        name="Current power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
    ),
    SwidgetHostSensorDescription(
        key="power_avg",
        function="power",
        field="avg",
        name="Average power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
    ),
    SwidgetHostSensorDescription(
        key="power_avg_on",
        function="power",
        field="avgOn",
        name="Average power while on",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
    ),
)


@dataclass(frozen=True, kw_only=True)
class SwidgetDiagnosticSensorDescription(SensorEntityDescription):
    """One numeric field out of a coordinator-held diagnostic snapshot."""

    field: str


CONNECTION_DIAGNOSTIC_SENSORS: tuple[SwidgetDiagnosticSensorDescription, ...] = (
    SwidgetDiagnosticSensorDescription(
        key="snr",
        field="snr",
        name="Signal-to-noise ratio",
        native_unit_of_measurement="dB",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SwidgetDiagnosticSensorDescription(
        key="ping_avg_ms",
        field="ping_avg_ms",
        name="Ping average",
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    SwidgetDiagnosticSensorDescription(
        key="packet_loss_pct",
        field="packet_loss_pct",
        name="Packet loss",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Swidget diagnostic sensors from a config entry."""
    coordinator: SwidgetDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        SwidgetHostTypeSensor(coordinator),
        SwidgetInsertTypeSensor(coordinator),
        SwidgetRssiSensor(coordinator),
        SwidgetIpAddressSensor(coordinator),
        SwidgetAutomationsSensor(coordinator),
        SwidgetInsertSelfDiagSensor(coordinator),
    ]
    entities.extend(
        SwidgetConnectionDiagnosticSensor(coordinator, description)
        for description in CONNECTION_DIAGNOSTIC_SENSORS
    )
    config = (
        coordinator.device.device_config.config
        if coordinator.device.device_config
        else {}
    )
    # One sensor per component on each assembly so the function list for
    # each component is visible directly on the device page (the state)
    # rather than buried under attributes.
    for assembly_key in ("host", "insert"):
        assembly = coordinator.device.assemblies.get(assembly_key)
        if assembly is None:
            continue
        for component_id in assembly.components:
            entities.append(
                SwidgetComponentSensor(coordinator, assembly_key, component_id)
            )
    # Active timer level (1-3) and human-readable mode for any host
    # component that exposes the 3-tier load timer. Skip fan hosts —
    # they share the ``timer`` tag but with a different (single
    # ``minutes`` field) shape, surfaced via the fan-specific
    # ``fan_timer_remaining`` sensor / speed override controls instead.
    host = coordinator.device.assemblies.get("host")
    if host is not None:
        for component_id, component in host.components.items():
            is_fan = (
                "exhaust" in component.functions
                or "supply" in component.functions
            )
            if "timer" in component.functions and not is_fan:
                entities.append(
                    SwidgetTimerLevelSensor(coordinator, component_id)
                )
                entities.append(
                    SwidgetTimerStatusSensor(coordinator, component_id)
                )
    # Insert measurement sensors driven by the description catalogue.
    # Detect by function presence on each insert component so a sensor
    # only materialises when the underlying datapoint actually exists.
    insert = coordinator.device.assemblies.get("insert")
    if insert is not None:
        for component_id, component in insert.components.items():
            for description in INSERT_SENSOR_DESCRIPTIONS:
                if description.function in component.functions:
                    entities.append(
                        SwidgetInsertSensor(coordinator, component_id, description)
                    )
    # Host-side fan sensors. Gated *both* on the host being a fan
    # (exhaust/supply present) AND on the specific function being
    # listed — the ``timer`` tag in particular is shared with the
    # 3-tier load-timer hosts but with a different payload shape, so
    # the function-presence check alone would mis-attach the
    # ``Fan timer remaining`` sensor to a 20/40/60 timer switch.
    if host is not None:
        for component_id, component in host.components.items():
            is_fan = (
                "exhaust" in component.functions
                or "supply" in component.functions
            )
            if not is_fan:
                continue
            model_code = str(getattr(component, "model_code", "") or "")
            for description in HOST_FAN_SENSOR_DESCRIPTIONS:
                if (
                    description.function in component.functions
                    and model_code not in description.not_model_codes
                ):
                    entities.append(
                        SwidgetHostFunctionSensor(
                            coordinator, component_id, description
                        )
                    )
            entities.append(
                SwidgetFanInfoSensor(
                    coordinator, component_id, "max_cfm", "Max CFM"
                )
            )
            entities.append(
                SwidgetFanInfoSensor(
                    coordinator, component_id, "model_code", "Model code"
                )
            )
            component_config = (
                config.get("host", {}).get("components", {}).get(component_id, {})
            )
            if "model" in component_config:
                entities.append(
                    SwidgetConfigValueSensor(
                        coordinator,
                        ("host", "components", component_id, "model"),
                        "Model setting",
                        "model_setting",
                        "mdi:chip",
                    )
                )
    # Host power sensors. Any component that declares the ``power``
    # function gets the trio (current / today's average / average-on).
    # Duplex outlets declare ``power`` on both sockets — including the
    # measurement-only one — so we iterate the full component list and
    # name them based on whether the component is controllable:
    #   - power + toggle → the controlled socket / load (no suffix when
    #     it's the only controlled one; ``(component N)`` if there are
    #     several, e.g. multi-load dimmers)
    #   - power but no toggle → the duplex's measurement-only socket,
    #     surfaced as ``(uncontrolled outlet)``
    if host is not None:
        power_components = [
            cid
            for cid, component in host.components.items()
            if "power" in component.functions
        ]
        controllable = [
            cid
            for cid in power_components
            if "toggle" in host.components[cid].functions
        ]
        for component_id in power_components:
            component = host.components[component_id]
            if "toggle" not in component.functions:
                name_suffix = "uncontrolled outlet"
            elif len(controllable) > 1:
                name_suffix = f"component {component_id}"
            else:
                name_suffix = ""
            for description in HOST_POWER_SENSOR_DESCRIPTIONS:
                entities.append(
                    SwidgetHostPowerSensor(
                        coordinator, component_id, description, name_suffix
                    )
                )
    if host is not None:
        entities.append(SwidgetHostErrorSensor(coordinator))
    async_add_entities(entities)


def _enum_value(value: object) -> str | None:
    """Return the underlying string for an Enum, or str() the value."""
    inner = getattr(value, "value", value)
    if inner is None or inner == -1:
        return None
    return str(inner)


def _assembly_type_label(
    coordinator: SwidgetDataUpdateCoordinator,
    enum_value: object,
    assembly_key: str,
) -> str | None:
    """Resolve an assembly type label.

    Prefer the SDK enum's friendly value; fall back to the raw string
    the device sent so an SDK that's behind on a new firmware type
    still surfaces something useful instead of "Unknown".
    """
    label = _enum_value(enum_value)
    if label is not None:
        return label
    assembly = coordinator.device.assemblies.get(assembly_key)
    if assembly is None:
        return None
    return getattr(assembly, "type", None) or None


class SwidgetInsertSensor(SwidgetEntity, SensorEntity):
    """Generic insert sensor driven by a SwidgetInsertSensorDescription.

    Reads ``description.field`` out of ``component.functions[description.function]``
    and reports unavailable when the function reports ``error != 0``
    (the SDK's MissingHardware signal).
    """

    entity_description: SwidgetInsertSensorDescription

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        component_id: str,
        description: SwidgetInsertSensorDescription,
    ) -> None:
        """Initialize an insert sensor for the given description."""
        super().__init__(coordinator)
        self.entity_description = description
        self._component_id = component_id
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_insert_{component_id}_{description.key}"
        )

    def _function_state(self) -> dict | None:
        """Return the live datapoint dict for this function, or None."""
        try:
            value = (
                self.coordinator.device.assemblies["insert"]
                .components[self._component_id]
                .functions.get(self.entity_description.function)
            )
        except (KeyError, AttributeError):
            return None
        return value if isinstance(value, dict) else None

    @property
    def available(self) -> bool:
        """Available once we've seen a valid (error-free) datapoint."""
        state = self._function_state()
        if state is None:
            return False
        # Per SDK: error != 0 means MissingHardware; readings aren't
        # meaningful in that case, so report unavailable rather than
        # surfacing stale or zeroed values.
        return int(state.get("error") or 0) == 0

    @property
    def native_value(self) -> float | int | str | None:
        """Return the field value pulled from the function datapoint."""
        state = self._function_state()
        if state is None:
            return None
        value = state.get(self.entity_description.field)
        if value is None:
            return None
        if isinstance(value, bool):
            # Booleans need to be excluded explicitly because they're a
            # subclass of int — handing one to a SensorEntity would
            # render as 1/0 and lie about the device class.
            return None
        if isinstance(value, (int, float, str)):
            return value
        return None


class SwidgetHostFunctionSensor(SwidgetEntity, SensorEntity):
    """Generic host-component sensor driven by SwidgetHostSensorDescription.

    Supports two payload shapes: nested (function value is a dict and
    the sensor reads ``description.field`` from it) and bare (function
    value is the scalar itself; ``description.field`` is ``None``). The
    fan-only ``mode``/``status``/``speed`` tags use the bare form per
    the SDK datapoint spec.
    """

    entity_description: SwidgetHostSensorDescription

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        component_id: str,
        description: SwidgetHostSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._component_id = component_id
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_host_{component_id}_{description.key}"
        )

    def _function_value(self) -> object | None:
        try:
            return (
                self.coordinator.device.assemblies["host"]
                .components[self._component_id]
                .functions.get(self.entity_description.function)
            )
        except (KeyError, AttributeError):
            return None

    def _component_functions(self) -> dict | None:
        """Return the whole function dict for this host component."""
        try:
            functions = (
                self.coordinator.device.assemblies["host"]
                .components[self._component_id]
                .functions
            )
        except (KeyError, AttributeError):
            return None
        return functions if isinstance(functions, dict) else None

    def _fan_is_off(self) -> bool:
        """Return True when the host toggle reports the ERV off."""
        functions = self._component_functions()
        if functions is None:
            return False
        toggle = functions.get("toggle")
        return isinstance(toggle, dict) and toggle.get("state") == "off"

    def _sentinel_active(self) -> bool:
        """Return True while the field reports a declared sentinel."""
        if not self.entity_description.sentinel_values:
            return False
        value = self._function_value()
        field = self.entity_description.field
        field_value = value if field is None else (
            value.get(field) if isinstance(value, dict) else None
        )
        return (
            isinstance(field_value, (int, float))
            and not isinstance(field_value, bool)
            and int(field_value) in self.entity_description.sentinel_values
        )

    @property
    def available(self) -> bool:
        # A sentinel reading means the measurement cannot exist in the
        # device's current mode (ERV airflow while recirculating), which
        # is Unavailable rather than Unknown — checked first because it
        # outranks a description default.
        if self._sentinel_active():
            return False
        # A synthetic standby value is always reportable, even if the
        # firmware omitted the raw function while the unit is off.
        if (
            self.entity_description.standby_value is not None
            and self._fan_is_off()
        ):
            return True
        # When the description supplies a default we're always able to
        # report *something* (the default), even if the firmware has
        # omitted the function or field — surface that as available so
        # the card doesn't show "Unavailable" for a normal resting state.
        if self.entity_description.default_value is not None:
            return True
        value = self._function_value()
        if value is None:
            return False
        # Bare-scalar readers (field is None) are "available" as long as
        # we have any value at all — the value itself is the reading.
        if self.entity_description.field is None:
            return True
        # Field readers need the field to actually exist in the function
        # dict. The firmware can ship an empty function payload (e.g. the
        # uncontrolled-outlet power dict on duplex outlets without
        # measurement on socket 1) — surface that as Unavailable rather
        # than Unknown so the device card honestly conveys "no reading"
        # instead of "stale value".
        if not isinstance(value, dict):
            return False
        return value.get(self.entity_description.field) is not None

    @property
    def native_value(self) -> float | int | str | None:
        default = self.entity_description.default_value
        # Mask the stale mode/speed string while the ERV is off, matching
        # the synthetic "standby"/"off" options in select.py.
        if (
            self.entity_description.standby_value is not None
            and self._fan_is_off()
        ):
            return self.entity_description.standby_value
        value = self._function_value()
        if value is None:
            return default
        if self.entity_description.field is None:
            # Bare-scalar functions (mode/status/speed) report directly.
            if isinstance(value, bool):
                return default
            if isinstance(value, (int, float, str)):
                return value
            return default
        if not isinstance(value, dict):
            return default
        field_value = value.get(self.entity_description.field)
        if field_value is None or isinstance(field_value, bool):
            return default
        if isinstance(field_value, (int, float, str)):
            if (
                isinstance(field_value, (int, float))
                and int(field_value) in self.entity_description.sentinel_values
            ):
                return default
            return field_value
        return default

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        """Expose the stale raw mode/speed while showing synthetic standby."""
        if self.entity_description.standby_value is None or not self._fan_is_off():
            return None
        value = self._function_value()
        if isinstance(value, str):
            return {"reported_value": value}
        return None


class SwidgetHostPowerSensor(SwidgetHostFunctionSensor):
    """Host power sensor with per-component name disambiguation.

    Duplex outlets declare ``power`` on both sockets, so two of these
    can land on a single device. The caller passes a name suffix —
    ``"uncontrolled outlet"`` for the duplex's measurement-only socket
    (no ``toggle``), ``"component N"`` for multi-load setups, or empty
    when no disambiguation is needed.
    """

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        component_id: str,
        description: SwidgetHostSensorDescription,
        name_suffix: str,
    ) -> None:
        super().__init__(coordinator, component_id, description)
        if name_suffix:
            self._attr_name = f"{description.name} ({name_suffix})"


class SwidgetHostTypeSensor(SwidgetEntity, SensorEntity):
    """Reports the host (base device) type, e.g. switch, outlet, dimmer.

    Named "Host" (not "Host type") so it sorts as a prefix before the
    "Host component N" entities on the device page — HA orders diagnostic
    entities alphabetically by display name.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Host"

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the host type sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_host_type"

    @property
    def native_value(self) -> str | None:
        """Return the host device type."""
        return _assembly_type_label(
            self.coordinator, self.coordinator.device.device_type, "host"
        )


class SwidgetInsertTypeSensor(SwidgetEntity, SensorEntity):
    """Reports the insert type, e.g. USB, TEMP HUMI MOTION, video.

    Named "Insert" (not "Insert type") so it sorts as a prefix before
    the "Insert component N" entities on the device page.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Insert"

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the insert type sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_insert_type"

    @property
    def native_value(self) -> str | None:
        """Return the insert type."""
        return _assembly_type_label(
            self.coordinator, self.coordinator.device.insert_type, "insert"
        )


class SwidgetRssiSensor(SwidgetEntity, SensorEntity):
    """WiFi signal strength in dBm.

    The SDK populates ``device.rssi`` from ``state["connection"]["rssi"]``
    inside ``process_state`` and falls back to ``0`` on exception. We
    treat ``0`` (and a missing attribute, before the first state
    arrives) as unavailable since 0 dBm is non-physical for a connected
    WiFi device — it's the SDK's missing-data sentinel.

    Disabled by default to match the HA convention for diagnostic WiFi
    RSSI sensors.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_name = "Signal strength"
    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the RSSI sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_rssi"

    def _rssi(self) -> int | None:
        value = getattr(self.coordinator.device, "rssi", None)
        if value in (None, 0):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @property
    def available(self) -> bool:
        return self._rssi() is not None

    @property
    def native_value(self) -> int | None:
        return self._rssi()


class SwidgetIpAddressSensor(SwidgetEntity, SensorEntity):
    """Current IP address of the device.

    The IP also drives ``configuration_url`` on the device card (the
    "Visit" link), but that hides the address itself behind the link
    label — surfacing it as a diagnostic sensor makes it visible at a
    glance for network troubleshooting.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "IP address"
    _attr_icon = "mdi:ip-network"

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the IP address sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_ip_address"

    @property
    def native_value(self) -> str | None:
        """Return the device's current IP address."""
        return getattr(self.coordinator.device, "ip_address", None) or None


class SwidgetConnectionDiagnosticSensor(SwidgetEntity, SensorEntity):
    """One Wi-Fi diagnostic from ``connection.diagnostics``.

    The SDK only retains RSSI, so the coordinator fetches the raw state
    on its slow extras cadence. Disabled by default: these are
    troubleshooting signals, not normal dashboard sensors.
    """

    entity_description: SwidgetDiagnosticSensorDescription
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:wifi-cog"

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        description: SwidgetDiagnosticSensorDescription,
    ) -> None:
        """Initialize a connection diagnostic sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_connection_{description.key}"
        )

    def _value(self) -> float | int | None:
        value = self.coordinator.connection_diagnostics.get(
            self.entity_description.field
        )
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return value

    @property
    def available(self) -> bool:
        return self._value() is not None

    @property
    def native_value(self) -> float | int | None:
        return self._value()


class SwidgetAutomationsSensor(SwidgetEntity, SensorEntity):
    """Device-local schedules/rules snapshot, read-only.

    The firmware runs its own automations; this surfaces the snapshot
    (count as state, full lists as attributes) for visibility. Disabled
    by default because most users use HA automations instead.
    """

    _attr_name = "Automations"
    _attr_icon = "mdi:robot"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the automations sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_automations"

    @property
    def available(self) -> bool:
        return self.coordinator.automations is not None

    @property
    def native_value(self) -> int | None:
        automations = self.coordinator.automations
        if automations is None:
            return None
        schedules = automations.get("schedules")
        rules = automations.get("rules")
        count = 0
        if isinstance(schedules, list):
            count += len(schedules)
        if isinstance(rules, list):
            count += len(rules)
        return count

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        automations = self.coordinator.automations
        if automations is None:
            return None
        return {
            "schedules": automations.get("schedules", []),
            "rules": automations.get("rules", []),
        }


class SwidgetInsertSelfDiagSensor(SwidgetEntity, SensorEntity):
    """Insert self-diagnostic error code from ``insert.errors``."""

    _attr_name = "Insert self-diagnostic"
    _attr_icon = "mdi:stethoscope"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the insert self-diagnostic sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_insert_self_diag"
        )

    @property
    def available(self) -> bool:
        return self.coordinator.insert_self_diag is not None

    @property
    def native_value(self) -> int | None:
        return self.coordinator.insert_self_diag


class SwidgetHostErrorSensor(SwidgetEntity, SensorEntity):
    """Summary-level host error code (``host.error``)."""

    _attr_name = "Host error"
    _attr_icon = "mdi:alert-circle-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: SwidgetDataUpdateCoordinator) -> None:
        """Initialize the host-error sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device.mac_address}_host_error"

    def _error(self) -> int | None:
        host = self.coordinator.device.assemblies.get("host")
        if host is None or host.error is None:
            return None
        try:
            return int(host.error)
        except (TypeError, ValueError):
            return None

    @property
    def available(self) -> bool:
        return self._error() is not None

    @property
    def native_value(self) -> int | None:
        return self._error()


class SwidgetFanInfoSensor(SwidgetEntity, SensorEntity):
    """Summary-level fan extras (``maxCFM`` / model code), diagnostic."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        component_id: str,
        key: str,
        name: str,
    ) -> None:
        """Initialize a fan info sensor."""
        super().__init__(coordinator)
        self._component_id = component_id
        self._key = key
        self._attr_name = name
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_host_{component_id}_{key}"
        )
        if key == "max_cfm":
            self._attr_icon = "mdi:speedometer"
            self._attr_native_unit_of_measurement = (
                UnitOfVolumeFlowRate.CUBIC_FEET_PER_MINUTE
            )
            self._attr_state_class = SensorStateClass.MEASUREMENT
        else:
            self._attr_icon = "mdi:identifier"

    def _value(self) -> float | int | str | None:
        try:
            component = (
                self.coordinator.device.assemblies["host"]
                .components[self._component_id]
            )
        except (KeyError, AttributeError):
            return None
        if self._key == "max_cfm":
            value = getattr(component, "max_cfm", None)
        else:
            value = getattr(component, "model_code", None)
        return value if isinstance(value, (int, float, str)) else None

    @property
    def available(self) -> bool:
        return self._value() is not None

    @property
    def native_value(self) -> float | int | str | None:
        return self._value()


class SwidgetConfigValueSensor(SwidgetEntity, SensorEntity):
    """Read-only numeric ``device_config`` leaf (diagnostic)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        path: tuple[str, ...],
        name: str,
        uid_suffix: str,
        icon: str,
    ) -> None:
        """Initialize a read-only config-value sensor."""
        super().__init__(coordinator)
        self._path = path
        self._attr_name = name
        self._attr_icon = icon
        component_id = (
            path[2]
            if len(path) > 2 and path[0] == "host" and path[1] == "components"
            else None
        )
        suffix = f"_{component_id}" if component_id else ""
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_{uid_suffix}{suffix}"
        )

    def _value(self) -> float | int | str | None:
        value = get_config_path(
            self.coordinator.device.device_config.config, self._path
        )
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None
        return value

    @property
    def available(self) -> bool:
        return super().available and self._value() is not None

    @property
    def native_value(self) -> float | int | str | None:
        return self._value()


class SwidgetTimerLevelSensor(SwidgetEntity, SensorEntity):
    """Active timer level (1-3) reported by a host load timer.

    Reads ``buttonLevel`` from the timer datapoint. Returns 0 when no
    timer is running. Useful for automations that branch on which
    preset is currently active.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Timer level"

    def __init__(
        self, coordinator: SwidgetDataUpdateCoordinator, component_id: str
    ) -> None:
        """Initialize the timer-level sensor."""
        super().__init__(coordinator)
        self._component_id = component_id
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_host_{component_id}_timer_level"
        )

    @property
    def native_value(self) -> int | None:
        """Return the active button-initiated timer level, or 0 if none."""
        try:
            value = (
                self.coordinator.device.assemblies["host"]
                .components[self._component_id]
                .functions.get("timer")
            )
        except (KeyError, AttributeError):
            return None
        if not isinstance(value, dict):
            return None
        return int(value.get("buttonLevel") or 0)


class SwidgetTimerStatusSensor(SwidgetEntity, SensorEntity):
    """Human-readable timer mode: "Off", "Timer N min", or "Permanent on".

    Pairs with the Timer slider so the device page reads in plain
    English at a glance, since the slider value alone (e.g. "255 min")
    doesn't convey the force-on mode.
    """

    _attr_name = "Timer status"

    def __init__(
        self, coordinator: SwidgetDataUpdateCoordinator, component_id: str
    ) -> None:
        """Initialize the timer-status sensor."""
        super().__init__(coordinator)
        self._component_id = component_id
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_host_{component_id}_timer_status"
        )

    @property
    def native_value(self) -> str | None:
        """Return a plain-English description of the current timer mode."""
        try:
            value = (
                self.coordinator.device.assemblies["host"]
                .components[self._component_id]
                .functions.get("timer")
            )
        except (KeyError, AttributeError):
            return None
        if not isinstance(value, dict):
            return None
        if int(value.get("buttonLevel") or 0) == 255:
            return "Permanent on"
        minutes = int(value.get("buttonTimer") or 0)
        if minutes > 0:
            return f"Timer {minutes} min"
        return "Off"

    @property
    def icon(self) -> str | None:
        """Match the slider's icon vocabulary so the two read together."""
        state = self.native_value
        if state == "Permanent on":
            return "mdi:infinity"
        if state and state.startswith("Timer "):
            return "mdi:timer-sand"
        if state == "Off":
            return "mdi:timer-off-outline"
        return None


class SwidgetComponentSensor(SwidgetEntity, SensorEntity):
    """One per component: state is the comma-joined function names."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: SwidgetDataUpdateCoordinator,
        assembly_key: str,
        component_id: str,
    ) -> None:
        """Initialize a single-component diagnostic sensor."""
        super().__init__(coordinator)
        self._assembly_key = assembly_key
        self._component_id = component_id
        self._attr_name = f"{assembly_key.capitalize()} component {component_id}"
        self._attr_unique_id = (
            f"{coordinator.device.mac_address}_{assembly_key}_component_{component_id}"
        )

    def _component(self):
        assembly = self.coordinator.device.assemblies.get(self._assembly_key)
        if assembly is None:
            return None
        return assembly.components.get(self._component_id)

    @property
    def native_value(self) -> str | None:
        """Return the comma-joined function names for this component.

        Reads ``summary_functions`` rather than ``functions.keys()`` so
        the value is the declared schema, not the runtime dict that
        gets state-only keys merged in by ``process_state`` (and would
        otherwise flap as those keys come and go on each summary rebuild).
        """
        component = self._component()
        if component is None:
            return None
        names = sorted(getattr(component, "summary_functions", ()) or ())
        return ", ".join(names) if names else "(no functions)"

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        """Expose function names plus their current values for inspection."""
        component = self._component()
        if component is None:
            return None
        return {
            "functions": dict(component.functions),
        }
