"""Event entities for IoX nodes that emit control verbs.

One entity per node whose nodedef declares a non-empty ``cmds.sends``
list; ``event_types`` derive from that list (slugified name → wire id).
Sub-button entities (KeypadLinc accessory buttons) are
disabled-by-default — a single keypad would otherwise register 6-8
unused entities.

Insteon paddles, keypad buttons and RemoteLincs (see
``uses_standard_button_types``) fire Home Assistant's standard button
event types, mirroring core ``isy994``: On/Off -> ``single_press``, Fast
On/Off -> ``multi_press`` (``press_count`` 2), Fade Up/Down ->
``long_press_start``, Fade Stop -> ``long_press_end``, with a
``direction`` attribute (``up``/``down``) for the two paddle positions.
Every event also carries the IoX command slug (``on``, ``fast_off``, …)
in the ``command`` attribute -- the name these entities used as their
``event_type`` before -- and the device triggers match on it, so saved
device-trigger automations keep working. Commands with no standard
equivalent (``brighten``/``dim``, plugin verbs) and all other nodes keep
the command slug as their ``event_type``.

A KeypadLinc/RemoteLinc sub-button's last-commanded level rides along
as the ``button_status`` extra-state-attribute (#85, amended per
#101) -- see ``ISYButtonEvent.extra_state_attributes`` for scoping and
staleness rules.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple

from homeassistant.components.event import (
    ButtonEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify
from pyisyox import Event, Node, NodeLifecycleAction, NodeLifecycleEvent
from pyisyox.constants import (
    CMD_FADE_DOWN,
    CMD_FADE_STOP,
    CMD_FADE_UP,
    CMD_OFF,
    CMD_OFF_FAST,
    CMD_ON,
    CMD_ON_FAST,
    Protocol,
)
from pyisyox.schema.nodedef import Command

from .entity import ISYNodeEntity, _resolve_device_info, node_status_int

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .models import IsyConfigEntry, IsyData

# EventEntity unique-id suffix; re-imported by models.py for stale-entity
# cleanup so both sides stay in sync.
EVENT_BUTTON_UNIQUE_ID_SUFFIX = "_button"

# Value of ``EventEntityStateAttribute.PRESS_COUNT`` (HA 2027.1+); the
# ``ATTR_PRESS_COUNT`` constant is deprecated and the enum member is newer
# than the minimum supported HA version.
_ATTR_PRESS_COUNT = "press_count"

# Verbs that mark a node as "button-shaped" → BUTTON device class.
# Motion/doorbell plugins (just DOORBELL_PRESS) get no device class.
_BUTTON_SHAPED_VERBS = frozenset({CMD_ON, CMD_OFF})


#: Event attribute carrying the IoX command slug (the pre-standard
#: ``event_type``); device triggers match on it.
ATTR_COMMAND: Final = "command"
ATTR_DIRECTION: Final = "direction"
DIRECTION_UP: Final = "up"
DIRECTION_DOWN: Final = "down"


class _StandardEvent(NamedTuple):
    """Standard button event type + direction/count for one IoX command."""

    event_type: ButtonEventType
    direction: str
    press_count: int | None = None


#: Same mapping as core ``isy994``. ``CMD_FADE_STOP`` isn't listed: it
#: maps to ``long_press_end`` and takes the direction of the fade it ends.
STANDARD_EVENTS: Final[dict[str, _StandardEvent]] = {
    CMD_ON: _StandardEvent(ButtonEventType.SINGLE_PRESS, DIRECTION_UP),
    CMD_OFF: _StandardEvent(ButtonEventType.SINGLE_PRESS, DIRECTION_DOWN),
    CMD_ON_FAST: _StandardEvent(ButtonEventType.MULTI_PRESS, DIRECTION_UP, 2),
    CMD_OFF_FAST: _StandardEvent(ButtonEventType.MULTI_PRESS, DIRECTION_DOWN, 2),
    CMD_FADE_UP: _StandardEvent(ButtonEventType.LONG_PRESS_START, DIRECTION_UP),
    CMD_FADE_DOWN: _StandardEvent(ButtonEventType.LONG_PRESS_START, DIRECTION_DOWN),
}


def event_type_for_command(command: Command) -> str:
    """Slug for a sent command — its name if it has one, else the wire id."""
    return slugify(command.name) or command.id.lower()


def uses_standard_button_types(node: Node, sent: set[str]) -> bool:
    """Whether ``node`` is a physical Insteon button that gets standard types.

    Derived from the nodedef rather than a type table: an Insteon node that
    sends both On and Fast On (a double tap) *and* either sends Fade Up (a
    hold) or accepts On (a load switch's own paddle). That covers
    SwitchLinc / KeypadLinc / InLineLinc / BallastLinc paddles, keypad
    buttons and RemoteLincs, and leaves out sensors that merely report
    On/Off (motion, EZIO inputs, BinaryAlarm, sirens), whose On is not a
    button press.
    """
    if node.protocol != Protocol.INSTEON:
        return False
    if not {CMD_ON, CMD_ON_FAST} <= sent:
        return False
    if CMD_FADE_UP in sent:
        return True
    nodedef = node.nodedef
    return nodedef is not None and any(cmd.id == CMD_ON for cmd in nodedef.cmds.accepts)


PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IsyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the IoX event platform."""
    isy_data = entry.runtime_data
    device_info = isy_data.devices
    async_add_entities(
        ISYButtonEvent(
            isy_data,
            node,
            isy_data.node_triggers[node.address],
            _resolve_device_info(device_info, node),
        )
        for node in isy_data.nodes[Platform.EVENT]
    )


class ISYButtonEvent(ISYNodeEntity, EventEntity):
    """Event entity that emits a node's sent control verbs."""

    _attr_has_entity_name = True
    _attr_translation_key = "button"

    def __init__(
        self,
        isy_data: IsyData,
        node: Node,
        triggers: list[Command],
        device_info: DeviceInfo | None = None,
    ) -> None:
        """Initialize the IoX button event entity."""
        super().__init__(isy_data, node, device_info=device_info)
        self._attr_unique_id = (
            f"{isy_data.uuid}_{node.address}{EVENT_BUTTON_UNIQUE_ID_SUFFIX}"
        )
        # Wire id -> command slug (the ``command`` attribute, and the
        # event_type for commands with no standard equivalent).
        self._command_by_control: dict[str, str] = {
            cmd.id: event_type_for_command(cmd) for cmd in triggers
        }
        sent = set(self._command_by_control)
        self._standard = uses_standard_button_types(node, sent)
        self._last_fade_direction: str | None = None
        self._attr_event_types = list(
            dict.fromkeys(self._event_type(cmd.id) for cmd in triggers)
        )
        if _BUTTON_SHAPED_VERBS.intersection(sent):
            self._attr_device_class = EventDeviceClass.BUTTON
        # KeypadLinc sub-buttons stay disabled by default; users opt in.
        if node.primary_address is not None:
            self._attr_entity_registry_enabled_default = False

    def _event_type(self, control: str) -> str:
        """The event_type ``control`` fires as on this entity."""
        if self._standard:
            if control == CMD_FADE_STOP:
                return ButtonEventType.LONG_PRESS_END
            if (standard := STANDARD_EVENTS.get(control)) is not None:
                return standard.event_type
        return self._command_by_control[control]

    async def async_added_to_hass(self) -> None:
        """Wildcard-subscribe to every control on this node — the event
        platform needs every verb, not just one."""
        events = self._isy_data.controller_events
        self.async_on_remove(
            events.subscribe_node(self._node.address, None, self._on_control)
        )
        self.async_on_remove(events.subscribe_lifecycle(self._on_lifecycle))
        self.async_on_remove(events.subscribe_ws_status(self._on_ws_status))

    @callback
    def _on_lifecycle(self, event: NodeLifecycleEvent) -> None:
        """Refresh availability when the controller toggles the node."""
        if event.node_address != self._node.address:
            return
        if event.action != NodeLifecycleAction.NODE_ENABLED:
            return
        self._attr_available = self._node.enabled
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict:
        """Last-commanded level for KeypadLinc/RemoteLinc sub-buttons
        (#85, option (b), amended per #101).

        Scoped to sub-button nodes only (``primary_address is not
        None``) -- a standalone node's own switch/light/sensor entity
        already surfaces its ``ST``, so this attribute only fills a
        real gap for KeypadLinc/RemoteLinc sub-buttons, which have no
        other entity of their own. Kept as ``Node.status``'s reported
        level, **not** coerced to a bool like
        ``ISYBinarySensorEntity.is_on`` — a button wired to a fade
        up/down load reports its current dim level here (already
        UOM-normalized by pyisyox, same as every other dimmable
        entity), not just on/off. Omitted entirely for nodes that
        don't report ``ST``, including the controller's own "unknown"
        marker, rather than showing a misleading ``None`` -- or worse,
        a fabricated int coerced from that marker.

        Only refreshed on a real press (see ``_on_control``) -- no
        independent ``ST``-driven update exists, so this can go stale
        relative to the physical device (e.g. the linked load changing
        state via another automation). Trust the button's actual LED
        state only via scene membership, not this attribute.
        """
        if self._node.primary_address is None:
            return {}
        status = node_status_int(self._node)
        return {} if status is None else {"button_status": status}

    @callback
    def _on_control(self, event: Event) -> None:
        """Fire the matching event_type when one of the node's verbs arrives.

        The wildcard subscription delivers *every* control on this node
        (status reports, etc.); only the ones declared in the nodedef's
        ``cmds.sends`` map to an event_type — the rest, including bare
        ``ST`` status reports, are ignored entirely. (#101: a prior
        version wrote ha state on every ``ST`` report to refresh
        ``button_status`` independently of a press, but that write
        fires ``state_changed`` regardless of ``stream_live``, so any
        out-of-band ``ST`` change produced a bare state-trigger fire
        with a stale ``event_type`` attribute.)

        The controller replays every node's *current* status on every
        WebSocket (re)connect (HA restart / config-entry reload / eisy
        blip). pyisyox holds ``EventStreamStatus.SYNCING`` until that
        replay drains; until then ``stream_live`` is False and we drop
        the frame for *event firing* — replayed status is not a live
        button press, and emitting it fires spurious automations on
        every connect.
        """
        if not self._isy_data.controller_events.stream_live:
            return
        control = event.control
        command = self._command_by_control.get(control)
        if command is None:
            return
        attributes: dict[str, str | int] = {}
        if self._standard:
            if control == CMD_FADE_STOP:
                # FADE_STOP has no direction of its own: it ends the last
                # fade. With no fade in progress, report no direction.
                if self._last_fade_direction is not None:
                    attributes[ATTR_DIRECTION] = self._last_fade_direction
                self._last_fade_direction = None
            elif (standard := STANDARD_EVENTS.get(control)) is not None:
                attributes[ATTR_DIRECTION] = standard.direction
                if standard.press_count is not None:
                    attributes[_ATTR_PRESS_COUNT] = standard.press_count
                if standard.event_type == ButtonEventType.LONG_PRESS_START:
                    self._last_fade_direction = standard.direction
        attributes[ATTR_COMMAND] = command
        if event.event_info:
            attributes["event_info"] = event.event_info
        self._trigger_event(self._event_type(control), attributes)
        self.async_write_ha_state()
