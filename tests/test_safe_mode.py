"""Tests for the safe mode sensor."""

from __future__ import annotations

import pytest
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pyisyox import Event, SystemEventControl, WebSocketEventStream
from pyisyox.constants import EventStreamStatus, SystemStatus
from pyisyox.testing import fire_event
from pytest_homeassistant.common import MockConfigEntry

from custom_components.udi_iox.const import DOMAIN


@pytest.fixture
def platforms() -> list[Platform]:
    return [Platform.BINARY_SENSOR]


def _state(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{entry.runtime_data.uuid}_safe_mode"
    )
    assert entity_id is not None
    return hass.states.get(entity_id).state


def _status(entry: MockConfigEntry, status: SystemStatus) -> None:
    fire_event(
        entry.runtime_data.root,
        Event(
            seqnum=0,
            timestamp="",
            control=SystemEventControl.SYSTEM_STATUS,
            action=status,
            node_address="",
            event_info="",
        ),
    )


async def test_safe_mode_follows_the_system_status(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    entry = init_integration
    assert _state(hass, entry) == "unknown"
    for status, state in (
        (SystemStatus.BUSY, "off"),
        (SystemStatus.SAFE_MODE, "on"),
        (SystemStatus.NOT_BUSY, "off"),
    ):
        _status(entry, status)
        await hass.async_block_till_done()
        assert _state(hass, entry) == state


async def test_busy_and_idle_do_not_update_the_entities(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    _status(init_integration, SystemStatus.BUSY)
    calls: list[None] = []
    init_integration.runtime_data.controller_events.subscribe_system_update(
        lambda: calls.append(None)
    )
    for status in (SystemStatus.IDLE, SystemStatus.BUSY, SystemStatus.NOT_BUSY):
        _status(init_integration, status)
    assert not calls


async def test_reconnect_forgets_the_old_status(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    entry = init_integration
    _status(entry, SystemStatus.SAFE_MODE)
    data = entry.runtime_data
    stream = WebSocketEventStream(data.root._client, data.root._dispatcher)
    data.root._ws = stream
    stream.add_status_listener(data.controller_events._on_ws_status)
    stream._notify(EventStreamStatus.INITIALIZING)
    stream._notify(EventStreamStatus.SYNCING)
    stream._notify(EventStreamStatus.CONNECTED)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, entry) == "unknown"
