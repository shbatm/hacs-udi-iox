"""Snapshot tests for the udi_iox event platform."""

from __future__ import annotations

import pytest
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    SnapshotAssertion,
    snapshot_platform,
)

from tests.conftest import isy_data_for


@pytest.fixture
def platforms() -> list[Platform]:
    return [Platform.EVENT]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_event_entities(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot every event entity created by the integration."""
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)


# --- Direct entity tests (cover event.py logic) ---


def _build_event_entity(controller, **node_record_kwargs):
    """Build a fully-wired ISYButtonEvent for direct unit testing."""
    from pyisyox.schema.cmd import Command
    from pyisyox.testing import make_node, make_node_record

    from custom_components.udi_iox.event import ISYButtonEvent

    record = make_node_record("AA AA AA 1", "Button", **node_record_kwargs)
    node = make_node(record, controller)
    isy_data = isy_data_for(controller)
    triggers = [Command(id="DON"), Command(id="DOF")]
    return ISYButtonEvent(isy_data, node=node, triggers=triggers, device_info=None)


async def test_event_on_control_fires_matching_event_type() -> None:
    """A DON/DOF control fires the matching event_type via _trigger_event."""
    from unittest.mock import patch

    from pyisyox import Event
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller)

    fired: list = []
    with (
        patch.object(
            type(entity),
            "_trigger_event",
            lambda self, ev, attrs=None: fired.append((ev, attrs)),
        ),
        patch.object(type(entity), "async_write_ha_state", lambda self: None),
    ):
        evt = Event(
            seqnum=0,
            timestamp="",
            control="DON",
            action="",
            node_address="AA AA AA 1",
            event_info="payload",
        )
        entity._on_control(evt)
    assert len(fired) == 1
    event_type, attrs = fired[0]
    # Only DON/DOF in the trigger list (no Fast On) -> not a standard-type
    # button, so the command slug (the wire id here: these Commands carry
    # no name) is still the event_type.
    assert event_type == "don"
    assert attrs == {"command": "don", "event_info": "payload"}


async def test_event_on_control_ignores_unknown_verb() -> None:
    """A control event not present in cmds.sends is ignored."""
    from unittest.mock import patch

    from pyisyox import Event
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller)

    fired: list = []
    with (
        patch.object(
            type(entity),
            "_trigger_event",
            lambda self, ev, attrs=None: fired.append(ev),
        ),
        patch.object(type(entity), "async_write_ha_state", lambda self: None),
    ):
        evt = Event(
            seqnum=0,
            timestamp="",
            control="UNKNOWN",
            action="",
            node_address="AA AA AA 1",
        )
        entity._on_control(evt)
    assert fired == []


async def test_event_on_control_suppressed_until_stream_live() -> None:
    """While pyisyox is replaying initial status (stream_live False),
    a matching control must NOT fire — the spurious-on-(re)connect
    guard. Once the replay drains (stream_live True) it fires."""
    from unittest.mock import patch

    from pyisyox import Event
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller)
    ce = entity._isy_data.controller_events
    ce.stream_live = False

    evt = Event(
        seqnum=0,
        timestamp="",
        control="DON",
        action="",
        node_address="AA AA AA 1",
    )
    fired: list = []
    with (
        patch.object(
            type(entity),
            "_trigger_event",
            lambda self, ev, attrs=None: fired.append(ev),
        ),
        patch.object(type(entity), "async_write_ha_state", lambda self: None),
    ):
        entity._on_control(evt)  # during replay → dropped
        assert fired == []
        ce.stream_live = True
        entity._on_control(evt)  # replay drained → fires
    assert len(fired) == 1


async def test_event_on_lifecycle_only_acts_on_node_enabled_for_this_address() -> None:
    """The lifecycle handler ignores events for other nodes and verbs
    that aren't NODE_ENABLED."""
    from dataclasses import replace
    from unittest.mock import patch

    from pyisyox import NodeLifecycleAction, NodeLifecycleEvent
    from pyisyox.testing import make_controller, make_load_result, make_node

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller)
    entity._attr_available = True

    with patch.object(type(entity), "async_write_ha_state", lambda self: None):
        # Other address → ignored; availability stays True.
        entity._on_lifecycle(
            NodeLifecycleEvent(
                action=NodeLifecycleAction.NODE_ENABLED.value,
                node_address="OTHER",
                raw_action=NodeLifecycleAction.NODE_ENABLED.value,
                seqnum=0,
            )
        )
        assert entity._attr_available is True

        # Other verb → ignored; availability stays True.
        entity._on_lifecycle(
            NodeLifecycleEvent(
                action="NN",
                node_address="AA AA AA 1",
                raw_action="NN",
                seqnum=0,
            )
        )
        assert entity._attr_available is True

        # Matching enable verb → updates availability from the node's
        # current enabled flag. Simulate the dispatcher mutating the
        # record by rebuilding the node off a disabled copy.
        entity._node = make_node(
            replace(entity._node._record, enabled=False), controller
        )
        entity._on_lifecycle(
            NodeLifecycleEvent(
                action=NodeLifecycleAction.NODE_ENABLED.value,
                node_address="AA AA AA 1",
                raw_action=NodeLifecycleAction.NODE_ENABLED.value,
                seqnum=0,
            )
        )
    assert entity._attr_available is False


# --- button_status attribute (#85, option (b), amended per #101) ---


def test_event_button_status_omitted_for_primary_node() -> None:
    """A standalone (non-sub-button) node never gets a button_status
    attribute, even when it reports a valid ST -- its own
    switch/light/sensor entity already surfaces that value (#101)."""
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller, status_value="128")
    assert entity._node.primary_address is None
    assert entity.extra_state_attributes == {}


def test_event_button_status_omitted_when_node_reports_no_st() -> None:
    """A sub-button with no ST property (plain pushbutton, motion /
    doorbell plugin) gets no button_status attribute at all -- not a
    misleading ``None``."""
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller, pnode="AA AA AA 0", properties={})
    assert entity.extra_state_attributes == {}


def test_event_button_status_omitted_on_isy_value_unknown() -> None:
    """A reported ``ISY_VALUE_UNKNOWN`` (``-inf``) sentinel is
    short-circuited by ``node_status_int`` before ``int(float(...))``,
    which raises ``OverflowError`` on ``-inf``."""
    from unittest.mock import MagicMock

    from pyisyox.client import NodePropertyValue
    from pyisyox.constants import ISY_VALUE_UNKNOWN
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller, pnode="AA AA AA 0")
    entity._node = MagicMock(
        primary_address="AA AA AA 0",
        status=NodePropertyValue(
            id="ST", value=ISY_VALUE_UNKNOWN, formatted="?", uom="0", name="Status"
        ),
    )
    assert entity.extra_state_attributes == {}


def test_event_button_status_reports_raw_level_not_a_bool() -> None:
    """A KeypadLinc sub-button wired to a fade up/down load reports its
    current dim level, not a coerced on/off bool. ``Node.status``
    normalizes the wire byte (0-255) to this nodedef's dimmable-editor
    percentage -- 128/255 -> 50 -- same normalization every other
    dimmable entity in this integration reads through."""
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller, pnode="AA AA AA 0", status_value="128")
    assert entity.extra_state_attributes == {"button_status": 50}


async def test_event_on_control_ignores_st_status_report() -> None:
    """An ST control never reaches _trigger_event or
    async_write_ha_state, live or during replay -- an unconditional
    ha-state write on ST previously caused spurious fires (#101, see
    event.py::_on_control)."""
    from unittest.mock import patch

    from pyisyox import Event
    from pyisyox.testing import make_controller, make_load_result

    controller = make_controller(make_load_result())
    entity = _build_event_entity(controller, pnode="AA AA AA 0")

    def _fires_nothing(*, stream_live: bool) -> None:
        entity._isy_data.controller_events.stream_live = stream_live
        fired: list = []
        written: list = []
        with (
            patch.object(
                type(entity),
                "_trigger_event",
                lambda self, ev, attrs=None: fired.append(ev),
            ),
            patch.object(
                type(entity), "async_write_ha_state", lambda self: written.append(1)
            ),
        ):
            evt = Event(
                seqnum=0,
                timestamp="",
                control="ST",
                action="0",
                node_address="AA AA AA 1",
            )
            entity._on_control(evt)
        assert fired == []
        assert written == []

    _fires_nothing(stream_live=False)
    _fires_nothing(stream_live=True)


# --- Standard button event types (Insteon paddles / keypads / remotes) ---


def _nodedef_entity(nodedef_id: str, *, family_id: str = "1"):
    """An ISYButtonEvent whose triggers are its nodedef's real ``cmds.sends``."""
    from pyisyox.testing import (
        make_controller,
        make_load_result,
        make_node,
        make_node_record,
    )

    from custom_components.udi_iox.event import ISYButtonEvent

    controller = make_controller(make_load_result())
    record = make_node_record(
        "AA AA AA 1", "Button", nodedef_id=nodedef_id, family_id=family_id
    )
    node = make_node(record, controller)
    assert node.nodedef is not None, nodedef_id
    triggers = list(node.nodedef.cmds.sends)
    return ISYButtonEvent(
        isy_data_for(controller), node=node, triggers=triggers, device_info=None
    )


def _press(entity, *controls: str) -> list[tuple[str, dict]]:
    """Feed ``controls`` to the entity; return the (event_type, attrs) fired."""
    from unittest.mock import patch

    from pyisyox import Event

    fired: list[tuple[str, dict]] = []
    with (
        patch.object(
            type(entity),
            "_trigger_event",
            lambda self, ev, attrs=None: fired.append((ev, attrs)),
        ),
        patch.object(type(entity), "async_write_ha_state", lambda self: None),
    ):
        for control in controls:
            entity._on_control(
                Event(
                    seqnum=0,
                    timestamp="",
                    control=control,
                    action="",
                    node_address="AA AA AA 1",
                )
            )
    return fired


@pytest.mark.parametrize(
    "nodedef_id",
    [
        "KeypadButton_ADV",
        "DimmerLampSwitch",
        "RelayLampSwitch_ADV",
        "BallastRelayLampSwitch",  # no fades, but accepts DON (its own paddle)
        "RemoteLinc2",  # #114
        "RemoteLinc2_ADV",  # #114
    ],
)
def test_insteon_buttons_use_standard_event_types(nodedef_id: str) -> None:
    """Insteon paddles, keypad buttons and RemoteLincs get the standard types."""
    from homeassistant.components.event import ButtonEventType, EventDeviceClass

    entity = _nodedef_entity(nodedef_id)
    assert entity.device_class == EventDeviceClass.BUTTON
    assert ButtonEventType.SINGLE_PRESS in entity.event_types
    assert ButtonEventType.MULTI_PRESS in entity.event_types
    # No legacy names for commands that have a standard equivalent.
    assert not {"on", "off", "fast_on", "fast_off", "fade_up", "fade_down"} & set(
        entity.event_types
    )


def test_standard_event_types_follow_the_nodedef() -> None:
    """Only types the node can send are declared; extra verbs keep their slug."""
    entity = _nodedef_entity("DimmerLampSwitch")
    assert entity.event_types == [
        "single_press",
        "multi_press",
        "long_press_start",
        "long_press_end",
        "brighten",
        "dim",
    ]
    ballast = _nodedef_entity("BallastRelayLampSwitch")
    assert ballast.event_types == ["single_press", "multi_press"]


@pytest.mark.parametrize(
    ("nodedef_id", "expected_types"),
    [
        ("PIR2844", ["on", "off"]),  # motion: On is not a press
        ("EZIO2x4_Input", ["on", "off"]),
        ("BinaryAlarm", ["on", "off", "fast_on", "fast_off"]),
        ("Siren", ["fast_on", "fast_off"]),
    ],
)
def test_non_button_insteon_nodes_keep_command_event_types(
    nodedef_id: str, expected_types: list[str]
) -> None:
    """Sensors that merely report On/Off keep the command slugs unchanged."""
    entity = _nodedef_entity(nodedef_id)
    assert entity.event_types == expected_types
    assert _press(entity, entity._node.nodedef.cmds.sends[0].id)[0][1] == {
        "command": expected_types[0]
    }


def test_standard_event_attributes_per_command() -> None:
    """Each Insteon command maps like core isy994, with the slug in ``command``."""
    entity = _nodedef_entity("KeypadButton_ADV")
    fired = _press(entity, "DON", "DOF", "DFON", "DFOF", "FDUP", "FDSTOP")
    assert fired == [
        ("single_press", {"direction": "up", "command": "on"}),
        ("single_press", {"direction": "down", "command": "off"}),
        (
            "multi_press",
            {"direction": "up", "press_count": 2, "command": "fast_on"},
        ),
        (
            "multi_press",
            {"direction": "down", "press_count": 2, "command": "fast_off"},
        ),
        ("long_press_start", {"direction": "up", "command": "fade_up"}),
        ("long_press_end", {"direction": "up", "command": "fade_stop"}),
    ]


def test_fade_stop_takes_direction_of_the_fade_it_ends() -> None:
    """FDSTOP reports the last fade's direction once; a bare stop has none."""
    entity = _nodedef_entity("KeypadButton_ADV")
    fired = _press(entity, "FDDOWN", "FDSTOP", "FDSTOP")
    assert fired[1] == ("long_press_end", {"direction": "down", "command": "fade_stop"})
    assert fired[2] == ("long_press_end", {"command": "fade_stop"})


def test_unmapped_command_on_standard_button_keeps_its_slug() -> None:
    """BRT/DIM have no standard equivalent: slug event_type, no direction."""
    entity = _nodedef_entity("DimmerLampSwitch")
    assert _press(entity, "BRT") == [("brighten", {"command": "brighten"})]


def test_non_insteon_node_is_never_standard() -> None:
    """The mapping is Insteon-only: the same nodedef on another family is not."""
    from pyisyox.testing import (
        make_controller,
        make_load_result,
        make_node,
        make_node_record,
    )

    from custom_components.udi_iox.event import uses_standard_button_types

    controller = make_controller(make_load_result())
    node = make_node(
        make_node_record("ZW 1", "Btn", nodedef_id="KeypadButton_ADV", family_id="4"),
        controller,
    )
    assert not uses_standard_button_types(node, {"DON", "DOF", "DFON", "FDUP"})
