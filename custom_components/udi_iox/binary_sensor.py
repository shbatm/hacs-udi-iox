"""Support for ISY binary sensors."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import STATE_ON, EntityCategory, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util
from pyisyox import Event, Group, Node, Program
from pyisyox.constants import (
    CMD_OFF,
    CMD_ON,
    COMMAND_FRIENDLY_NAME,
    ISY_VALUE_UNKNOWN,
    PROP_STATUS,
    Protocol,
)

from .const import (
    _LOGGER,
    BINARY_SENSOR_DEVICE_TYPES_ISY,
    BINARY_SENSOR_DEVICE_TYPES_ZWAVE,
    REBOOT_REQUIRED_UNIQUE_ID_SUFFIX,
    SAFE_MODE_UNIQUE_ID_SUFFIX,
    SUBNODE_CLIMATE_COOL,
    SUBNODE_CLIMATE_HEAT,
    SUBNODE_DUSK_DAWN,
    SUBNODE_HEARTBEAT,
    SUBNODE_LOW_BATTERY,
    SUBNODE_MOTION_DISABLED,
    SUBNODE_NEGATIVE,
    SUBNODE_TAMPER,
    TYPE_CATEGORY_CLIMATE,
    TYPE_INSTEON_MOTION,
)
from .entity import (
    ISYGroupEntity,
    ISYNodeEntity,
    ISYProgramEntity,
    ISYSystemEntity,
    NodeEventType,
    _group_device_info,
    _resolve_device_info,
    node_status_int,
)
from .models import IsyConfigEntry, IsyData
from .program_device import (
    PROGRAM_BINARY_STATUS_SUFFIX,
    ISYProgramDeviceEntity,
)

DEVICE_PARENT_REQUIRED = [
    BinarySensorDeviceClass.OPENING,
    BinarySensorDeviceClass.MOISTURE,
    BinarySensorDeviceClass.MOTION,
]

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IsyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the ISY binary sensor platform."""
    entities: list[
        ISYInsteonBinarySensorEntity
        | ISYBinarySensorEntity
        | ISYBinarySensorHeartbeat
        | ISYBinarySensorProgramEntity
        | ISYGroupBinarySensorEntity
    ] = []
    entities_by_address: dict[
        str,
        ISYInsteonBinarySensorEntity
        | ISYBinarySensorEntity
        | ISYBinarySensorHeartbeat
        | ISYBinarySensorProgramEntity,
    ] = {}
    child_nodes: list[
        tuple[Node, BinarySensorDeviceClass | None, str | None, DeviceInfo | None]
    ] = []
    entity: (
        ISYInsteonBinarySensorEntity
        | ISYBinarySensorEntity
        | ISYBinarySensorHeartbeat
        | ISYBinarySensorProgramEntity
    )

    isy_data = entry.runtime_data
    devices: dict[str, DeviceInfo] = isy_data.devices
    for node in isy_data.nodes[Platform.BINARY_SENSOR]:
        assert isinstance(node, Node)
        device_info = _resolve_device_info(devices, node)
        device_class, device_type = _detect_device_type_and_class(node)
        if node.protocol == Protocol.INSTEON:
            if node.primary_address is not None:
                # We'll process the Insteon child nodes last, to ensure all parent
                # nodes have been processed
                child_nodes.append((node, device_class, device_type, device_info))
                continue
            entity = ISYInsteonBinarySensorEntity(
                isy_data, node=node, device_class=device_class, device_info=device_info
            )
        else:
            entity = ISYBinarySensorEntity(
                isy_data, node=node, device_class=device_class, device_info=device_info
            )
        entities.append(entity)
        entities_by_address[node.address] = entity

    # Handle some special child node cases for Insteon Devices
    for node, device_class, device_type, device_info in child_nodes:
        subnode_id = int(node.address.split(" ")[-1], 16)
        # Handle Insteon Thermostats
        if device_type is not None and device_type.startswith(TYPE_CATEGORY_CLIMATE):
            if subnode_id == SUBNODE_CLIMATE_COOL:
                # Subnode 2 is the "Cool Control" sensor.
                entity = ISYInsteonBinarySensorEntity(
                    isy_data,
                    node,
                    BinarySensorDeviceClass.COLD,
                    False,
                    device_info=device_info,
                )
                entities.append(entity)
            elif subnode_id == SUBNODE_CLIMATE_HEAT:
                entity = ISYInsteonBinarySensorEntity(
                    isy_data,
                    node,
                    BinarySensorDeviceClass.HEAT,
                    False,
                    device_info=device_info,
                )
                entities.append(entity)
            continue

        if device_class in DEVICE_PARENT_REQUIRED:
            parent_entity = entities_by_address.get(node.primary_address)
            if not parent_entity:
                _LOGGER.error(
                    "Node %s has parent %s but no device was created for it",
                    node.address,
                    node.primary_address,
                )
                continue

        if device_class in (
            BinarySensorDeviceClass.OPENING,
            BinarySensorDeviceClass.MOISTURE,
        ):
            # These sensors use an optional "negative" subnode 2 to
            # snag all state changes
            if subnode_id == SUBNODE_NEGATIVE:
                assert isinstance(parent_entity, ISYInsteonBinarySensorEntity)
                parent_entity.add_negative_node(node)
            elif subnode_id == SUBNODE_HEARTBEAT:
                assert isinstance(parent_entity, ISYInsteonBinarySensorEntity)
                # Subnode 4 is the heartbeat node — separate binary_sensor.
                entity = ISYBinarySensorHeartbeat(
                    isy_data, node, parent_entity, device_info=device_info
                )
                entities.append(entity)
            continue
        if (
            device_class == BinarySensorDeviceClass.MOTION
            and device_type is not None
            and any(device_type.startswith(t) for t in TYPE_INSTEON_MOTION)
        ):
            assert isinstance(parent_entity, ISYInsteonBinarySensorEntity)
            initial_state = None if parent_entity.state is None else False
            if subnode_id == SUBNODE_DUSK_DAWN:
                entity = ISYInsteonBinarySensorEntity(
                    isy_data,
                    node,
                    BinarySensorDeviceClass.LIGHT,
                    device_info=device_info,
                )
                entities.append(entity)
                continue
            if subnode_id == SUBNODE_LOW_BATTERY:
                entity = ISYInsteonBinarySensorEntity(
                    isy_data,
                    node,
                    BinarySensorDeviceClass.BATTERY,
                    initial_state,
                    device_info=device_info,
                )
                entities.append(entity)
                continue
            if subnode_id in SUBNODE_TAMPER:
                entity = ISYInsteonBinarySensorEntity(
                    isy_data,
                    node,
                    BinarySensorDeviceClass.PROBLEM,
                    initial_state,
                    device_info=device_info,
                )
                entities.append(entity)
                continue
            if subnode_id in SUBNODE_MOTION_DISABLED:
                entity = ISYInsteonBinarySensorEntity(
                    isy_data, node, device_info=device_info
                )
                entities.append(entity)
                continue

        # We don't yet have any special logic for other sensor
        # types, so add the nodes as individual devices
        entity = ISYBinarySensorEntity(
            isy_data, node=node, device_class=device_class, device_info=device_info
        )
        entities.append(entity)

    for name, status, _ in isy_data.programs[Platform.BINARY_SENSOR]:
        entities.append(ISYBinarySensorProgramEntity(isy_data, name, status))

    for program in isy_data.program_devices:
        device_info = devices.get(f"program_{program.address}")
        if device_info is None:
            continue
        entities.append(
            ISYProgramDeviceStatusBinarySensor(isy_data, program, device_info)
        )

    for node, control in isy_data.aux_properties[Platform.BINARY_SENSOR]:
        _LOGGER.debug("Loading %s %s", node.name, COMMAND_FRIENDLY_NAME.get(control))
        entities.append(
            ISYBinarySensorEntity(
                isy_data,
                node=node,
                control=control,
                unique_id=f"{isy_data.uid_base(node)}_{control}",
                device_info=_resolve_device_info(devices, node),
            )
        )

    # Sensor-marked scenes (hacs-udi-iox#84) — read-only group state.
    # Device attachment (single-controller → that controller's device,
    # else hub) is shared with the switch counterpart via
    # _group_device_info so the rule can't diverge between platforms.
    for group in isy_data.group_sensors:
        entities.append(
            ISYGroupBinarySensorEntity(
                isy_data,
                node=group,
                device_info=_group_device_info(isy_data, group, devices),
            )
        )
    async_add_entities(
        [ISYRebootRequiredSensor(isy_data), ISYSafeModeSensor(isy_data), *entities]
    )


def _detect_device_type_and_class(
    node: Node,
) -> tuple[BinarySensorDeviceClass | None, str | None]:
    try:
        device_type = node.type
    except AttributeError:
        # The type attribute didn't exist in the ISY's API response
        return (None, None)

    # Z-Wave Devices: ``node.zwave_props`` carries the parsed ``devtype``
    # block (``cat`` / ``mfg`` / ``gen``); ``category`` is the Z-Wave
    # generic-class id we sort against BINARY_SENSOR_DEVICE_TYPES_ZWAVE.
    if node.protocol == Protocol.ZWAVE and node.zwave_props is not None:
        device_type = f"Z{node.zwave_props.category}"
        for device_class, values in BINARY_SENSOR_DEVICE_TYPES_ZWAVE.items():
            if node.zwave_props.category in values:
                return device_class, device_type
        return (None, device_type)

    # Other devices (incl Insteon.)
    for device_class, values in BINARY_SENSOR_DEVICE_TYPES_ISY.items():
        if any(device_type.startswith(t) for t in values):
            return device_class, device_type
    return (None, device_type)


class ISYBinarySensorEntity(ISYNodeEntity, BinarySensorEntity):
    """Representation of a basic ISY binary sensor device."""

    def __init__(
        self,
        isy_data: IsyData,
        node: Node,
        control: str = PROP_STATUS,
        device_class: BinarySensorDeviceClass | None = None,
        unknown_state: bool | None = None,
        device_info: DeviceInfo | None = None,
        unique_id: str | None = None,
    ) -> None:
        """Initialize the IoX binary sensor device."""
        super().__init__(
            isy_data,
            node,
            control=control,
            unique_id=unique_id,
            device_info=device_info,
        )
        self._attr_device_class = device_class

    @property
    def is_on(self) -> bool | None:
        """Get whether the ISY binary sensor device is on.

        ``NodePropertyValue.value`` is a *string* off the wire ("0" /
        "1"; "0" / "100" for the UOM-78/79 on-off/open-closed forms).
        Coerce numerically — ``bool("0")`` is ``True`` in Python, so
        string-truthiness pins every binary sensor permanently on.
        Non-numeric / empty → ``None`` (unknown).
        """
        node_prop = self._node.properties.get(self._control)
        if node_prop is None or node_prop.value is None or node_prop.value == "":
            return None
        try:
            return bool(int(float(node_prop.value)))
        except (TypeError, ValueError):
            return None


class ISYInsteonBinarySensorEntity(ISYBinarySensorEntity):
    """Insteon binary sensor — folds positive + optional negative subnodes
    into one HA entity."""

    _node: Node

    def __init__(
        self,
        isy_data: IsyData,
        node: Node,
        device_class: BinarySensorDeviceClass | None = None,
        unknown_state: bool | None = None,
        device_info: DeviceInfo | None = None,
    ) -> None:
        """Initialize the IoX Insteon binary sensor device."""
        super().__init__(
            isy_data, node=node, device_class=device_class, device_info=device_info
        )
        self._negative_node: Node | None = None
        self._heartbeat_device: ISYBinarySensorHeartbeat | None = None
        if node_status_int(self._node) is None:
            self._computed_state = unknown_state
            self._status_was_unknown = True
        else:
            self._computed_state = bool(node_status_int(self._node))
            self._status_was_unknown = False

    async def async_added_to_hass(self) -> None:
        """Subscribe to the node and subnode event streams."""
        await super().async_added_to_hass()

        events = self._isy_data.controller_events
        # Subscribe to *every* control on the positive node — the
        # handler dispatches on event.control internally (DON, DOF,
        # FDUP, FDDOWN, FDSTOP, …).
        self.async_on_remove(
            events.subscribe_node(
                self._node.address, None, self._async_positive_node_control_handler
            )
        )

        if self._negative_node is not None:
            self.async_on_remove(
                events.subscribe_node(
                    self._negative_node.address,
                    None,
                    self._async_negative_node_control_handler,
                )
            )

    def add_heartbeat_device(self, entity: ISYBinarySensorHeartbeat | None) -> None:
        """Wire the heartbeat partner; any parent activity also counts
        as a heartbeat."""
        self._heartbeat_device = entity

    def _async_heartbeat(self) -> None:
        """Send a heartbeat to our heartbeat device, if we have one."""
        if self._heartbeat_device is not None:
            self._heartbeat_device.async_heartbeat()

    def add_negative_node(self, child: Node) -> None:
        """Add a negative node to this binary sensor device.

        The negative node is a node that can receive the 'off' events
        for the sensor, depending on device configuration and type.
        """
        self._negative_node = child

        # If the negative node has a value, it means the negative node is
        # in use for this device. Next we need to check to see if the
        # negative and positive nodes disagree on the state (both ON or
        # both OFF).
        if node_status_int(
            self._negative_node
        ) != ISY_VALUE_UNKNOWN and node_status_int(
            self._negative_node
        ) == node_status_int(self._node):
            # The states disagree, therefore we cannot determine the state
            # of the sensor until we receive our first ON event.
            self._computed_state = None

    @callback
    def _async_negative_node_control_handler(self, event: Event) -> None:
        """Handle an "On" control event from the "negative" node."""
        if event.control == CMD_ON:
            _LOGGER.debug(
                "Sensor %s turning Off via the Negative node sending a DON command",
                self.name,
            )
            self._computed_state = False
            self.async_write_ha_state()
            self._async_heartbeat()

    @callback
    def _async_positive_node_control_handler(self, event: Event) -> None:
        """Primary-node On/Off; some devices route Off through the
        negative node instead."""
        if event.control == CMD_ON:
            _LOGGER.debug(
                "Sensor %s turning On via the Primary node sending a DON command",
                self.name,
            )
            self._computed_state = True
            self.async_write_ha_state()
            self._async_heartbeat()
        if event.control == CMD_OFF:
            _LOGGER.debug(
                "Sensor %s turning Off via the Primary node sending a DOF command",
                self.name,
            )
            self._computed_state = False
            self.async_write_ha_state()
            self._async_heartbeat()

    @callback
    def async_on_update(self, event: NodeEventType, key: str) -> None:
        """Mostly ignored — control events drive state. Edge case: a
        post-ISY-reboot leak sensor reports DRY via a status update
        (no accompanying Control event) on the first heartbeat."""
        if self._status_was_unknown and self._computed_state is None:
            self._computed_state = bool(node_status_int(self._node))
            self._status_was_unknown = False
            self.async_write_ha_state()
            self._async_heartbeat()

    @property
    def is_on(self) -> bool | None:
        """Insteon leak sensors report DRY=On (not WET) and dusk/dawn
        sensors report DUSK=On — both inverted on the LIGHT / MOISTURE
        device classes."""
        if self._computed_state is None:
            # Do this first so we don't invert None on moisture or light sensors
            return None

        if self.device_class in (
            BinarySensorDeviceClass.LIGHT,
            BinarySensorDeviceClass.MOISTURE,
        ):
            return not self._computed_state

        return self._computed_state


class ISYBinarySensorHeartbeat(ISYNodeEntity, BinarySensorEntity, RestoreEntity):
    """Representation of the battery state of an ISY sensor."""

    _node: Node
    _attr_device_class: BinarySensorDeviceClass = BinarySensorDeviceClass.BATTERY

    def __init__(
        self,
        isy_data: IsyData,
        node: Node,
        parent_device: ISYInsteonBinarySensorEntity,
        device_info: DeviceInfo | None = None,
    ) -> None:
        """Defaults OFF (Normal); flips ON (Low Battery) after 25 h
        without a heartbeat. Restores the prior ON state across restarts."""
        super().__init__(isy_data, node, device_info=device_info)
        self._parent_device = parent_device
        self._heartbeat_timer: CALLBACK_TYPE | None = None
        self._computed_state: bool | None = None
        if self.state is None:
            self._computed_state = False

    async def async_added_to_hass(self) -> None:
        """Subscribe to the node + sub-events."""
        await super().async_added_to_hass()

        self.async_on_remove(
            self._isy_data.controller_events.subscribe_node(
                self._node.address, None, self._heartbeat_node_control_handler
            )
        )

        # Any parent activity also counts as a heartbeat; unlink on removal
        # so the parent doesn't keep calling a removed entity.
        self._parent_device.add_heartbeat_device(self)
        self.async_on_remove(lambda: self._parent_device.add_heartbeat_device(None))

        # Start the timer on bootup, so we can change from UNKNOWN to OFF
        self._restart_timer()
        self.async_on_remove(self._cancel_timer)

        # Only restore the state if it was previously ON (Low Battery)
        if (
            last_state := await self.async_get_last_state()
        ) is not None and last_state.state == STATE_ON:
            self._computed_state = True

    def _heartbeat_node_control_handler(self, event: Event) -> None:
        """Update the heartbeat timestamp when any ON/OFF event is sent.

        The ISY uses both DON and DOF commands (alternating) for a heartbeat.
        """
        if event.control in (CMD_ON, CMD_OFF):
            self.async_heartbeat()

    @callback
    def async_heartbeat(self) -> None:
        """Mark online + restart the 25 h timer; any parent activity
        also counts as a heartbeat (mitigates a single missed beat)."""
        self._computed_state = False
        self._restart_timer()
        self.async_write_ha_state()

    def _cancel_timer(self) -> None:
        """Cancel the 25 hour timer."""
        if self._heartbeat_timer is not None:
            self._heartbeat_timer()
            self._heartbeat_timer = None

    def _restart_timer(self) -> None:
        """Restart the 25 hour timer."""
        self._cancel_timer()

        @callback
        def timer_elapsed(now: datetime) -> None:
            """Heartbeat missed; set state to ON to indicate dead battery."""
            self._computed_state = True
            self._heartbeat_timer = None
            self.async_write_ha_state()

        point_in_time = dt_util.utcnow() + timedelta(hours=25)
        _LOGGER.debug(
            "%s heartbeat timer starting; timeout at: %s",
            self.name,
            point_in_time,
        )

        self._heartbeat_timer = async_track_point_in_utc_time(
            self.hass, timer_elapsed, point_in_time
        )

    @callback
    def async_on_update(self, event: NodeEventType, key: str) -> None:
        """Ignore node status updates.

        We listen directly to the Control events for this device.
        """

    @property
    def is_on(self) -> bool:
        """Get whether the ISY binary sensor device is on.

        Note: This method will return false if the current state is UNKNOWN
        which occurs after a restart until the first heartbeat or control
        parent control event is received.
        """
        return bool(self._computed_state)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Get the state attributes for the device."""
        return {"parent_entity_id": self._parent_device.entity_id}


class ISYBinarySensorProgramEntity(ISYProgramEntity, BinarySensorEntity):
    """Representation of an ISY binary sensor program.

    Reads the program's bool ``status`` directly. No subnode logic;
    binary sensor programs only have a status program (no actions).
    """

    @property
    def is_on(self) -> bool:
        """Get whether the program's last evaluation was True."""
        return self._node.status


class ISYProgramDeviceStatusBinarySensor(ISYProgramDeviceEntity, BinarySensorEntity):
    """Program last-evaluation result, exposed under the program device."""

    _attr_translation_key = "program_status"
    _attr_icon = "mdi:script-text-outline"

    def __init__(
        self, isy_data: IsyData, program: Program, device_info: DeviceInfo
    ) -> None:
        """Initialize the program-status binary sensor."""
        super().__init__(
            isy_data,
            program,
            device_info,
            suffix=PROGRAM_BINARY_STATUS_SUFFIX,
        )

    @property
    def is_on(self) -> bool:
        """The program's last-evaluation result."""
        return bool(self._node.status)


class ISYGroupBinarySensorEntity(ISYGroupEntity, BinarySensorEntity):
    """A sensor-marked IoX scene as a read-only binary sensor.

    The default scene platform is ``switch`` (``ISYGroupSwitchEntity``);
    tagging the scene name with the configured ``sensor_string`` routes
    it here instead — for fire-and-observe scenes the user wants to
    watch but not control from HA (hacs-udi-iox#84). State mirrors the
    switch's: ``group_any_on`` (any member non-zero), kept live by the
    member→group event re-emit in pyisyox.
    """

    _node: Group
    _attr_icon: str = "mdi:google-circles-communities"

    @property
    def is_on(self) -> bool:
        """True iff any member node is currently on."""
        return self._node.group_any_on


class ISYRebootRequiredSensor(ISYSystemEntity, BinarySensorEntity):
    """On when the eisy needs a reboot to finish an upgrade."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "reboot_required"

    def __init__(self, isy_data: IsyData) -> None:
        """Initialize the sensor."""
        super().__init__(isy_data, REBOOT_REQUIRED_UNIQUE_ID_SUFFIX)
        self._update_attrs()

    @callback
    def _update_attrs(self) -> None:
        self._attr_is_on = self._isy_data.controller_events.reboot_required


class ISYSafeModeSensor(ISYSystemEntity, BinarySensorEntity):
    """On when IoX reports that it is in safe mode."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "safe_mode"

    def __init__(self, isy_data: IsyData) -> None:
        """Initialize the sensor."""
        super().__init__(isy_data, SAFE_MODE_UNIQUE_ID_SUFFIX)
        self._update_attrs()

    @callback
    def _update_attrs(self) -> None:
        self._attr_is_on = self._isy_data.controller_events.safe_mode
