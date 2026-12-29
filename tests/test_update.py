"""Tests for the update entity, reboot sensor and upgrade tracking."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pyisyox import (
    AuthError,
    ClientError,
    Controller,
    Event,
    HTTPError,
    SystemEventControl,
    SystemUpgradeAction,
    WebSocketEventStream,
)
from pyisyox.constants import EventStreamStatus
from pyisyox.testing import fire_event, make_package_record
from pytest_homeassistant.common import (
    MockConfigEntry,
    SnapshotAssertion,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.udi_iox.const import CONF_ENABLE_UPGRADE, DOMAIN
from custom_components.udi_iox.controller_events import (
    UPGRADE_FINISH_TIMEOUT,
    UPGRADE_START_TIMEOUT,
)

IOX_NOTES = """ISY Service for Universal Devices Running on X (IoX)<br />
<strong>Release notes for: 6.1.2_33 12/22/2026</strong><br />
- Fixed Z-Wave locking issue &amp; a &lt;crash&gt;
<strong>Release notes for: 6.1.2_22 12/09/2026</strong><br />
- Second
<strong>Release notes for: 6.1.2_14 10/28/2026</strong><br />
- Already installed
"""
UI_NOTES = (
    "eisy-ui\n\nRelease notes for 1.5.3\n- New\n\nRelease notes for 1.4.13\n- Old\n"
)


@pytest.fixture
def packages() -> dict:
    """An update for IoX and eisy-ui."""
    return {
        "eisyui": make_package_record(
            "eisyui", "1.4.13", "1.5.3", description=UI_NOTES
        ),
        "isy": make_package_record(
            "isy", "6.1.2_18", "6.1.2_33", description=IOX_NOTES
        ),
        "mosquitto": make_package_record("mosquitto", "2.0.18"),
    }


@pytest.fixture
def populated_controller(populated_controller, packages) -> Controller:
    populated_controller._loaded.packages = packages
    return populated_controller


@pytest.fixture
def platforms() -> list[Platform]:
    return [Platform.UPDATE]


def _state(hass: HomeAssistant, entry: MockConfigEntry, platform: str, suffix: str):
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.runtime_data.uuid}_{suffix}"
    )
    assert entity_id is not None
    return hass.states.get(entity_id)


def _update(hass: HomeAssistant, entry: MockConfigEntry):
    return _state(hass, entry, "update", "system_update")


def _upgrade_event(entry: MockConfigEntry, action: str) -> None:
    fire_event(
        entry.runtime_data.root,
        Event(
            seqnum=0,
            timestamp="",
            control=SystemEventControl.SYSTEM_UPGRADE,
            action=action,
            node_address="",
            formatted_action="",
            event_info="",
        ),
    )


def _use_stream(entry: MockConfigEntry) -> WebSocketEventStream:
    """Attach a real stream object that hasn't connected yet."""
    data = entry.runtime_data
    stream = WebSocketEventStream(data.root._client, data.root._dispatcher)
    data.root._ws = stream
    stream.add_status_listener(data.controller_events._on_ws_status)
    stream._notify(EventStreamStatus.INITIALIZING)
    stream._notify(EventStreamStatus.SYNCING)
    return stream


async def test_update_entity(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    await snapshot_platform(hass, entity_registry, snapshot, init_integration.entry_id)
    state = _update(hass, init_integration)
    assert state.state == "on"
    assert state.attributes["installed_version"] == "6.1.2_18"
    assert state.attributes["latest_version"] == "6.1.2_33"
    assert state.attributes["release_summary"] == "Also updates eisy-ui to 1.5.3"


async def test_release_notes_cover_new_releases_only(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "update/release_notes",
            "entity_id": _update(hass, init_integration).entity_id,
        }
    )
    result = (await client.receive_json())["result"]
    assert result["release_notes"] == (
        "## IoX 6.1.2_18 → 6.1.2_33\n\n"
        "### 6.1.2_33 12/22/2026\n\n"
        "- Fixed Z-Wave locking issue &amp; a &lt;crash&gt;\n\n"
        "### 6.1.2_22 12/09/2026\n\n- Second\n\n"
        "## eisy-ui 1.4.13 → 1.5.3\n\n### 1.5.3\n\n- New"
    )


@pytest.mark.parametrize(
    ("packages", "state", "latest"),
    [
        ({"isy": make_package_record("isy", "6.0.5_1")}, "off", "6.0.5_1"),
        (
            {
                "isy": make_package_record("isy", "6.1.2_33"),
                "udx": make_package_record("udx", "5.5.0", "5.5.0_5"),
            },
            "on",
            "6.1.2_33 + UDX 5.5.0_5",
        ),
        ({}, "unknown", None),
    ],
    ids=["up to date", "other package only", "no package list"],
)
async def test_update_state(
    hass: HomeAssistant, init_integration: MockConfigEntry, state: str, latest: str
) -> None:
    update = _update(hass, init_integration)
    assert update.state == state
    assert update.attributes["latest_version"] == latest


@pytest.mark.parametrize(
    "packages",
    [
        {
            "isy": make_package_record(
                "isy", "6.1.2_33", description=IOX_NOTES, running_version="6.0.5"
            )
        }
    ],
)
@pytest.mark.parametrize("platforms", [[Platform.UPDATE, Platform.BINARY_SENSOR]])
async def test_installed_but_not_running(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The package list shows the new version while the old one still runs."""
    entry = init_integration
    update = _update(hass, entry)
    assert update.state == "on"
    assert update.attributes["installed_version"] == "6.0.5"
    assert update.attributes["latest_version"] == "6.1.2_33"
    assert "still runs 6.0.5" in update.attributes["release_summary"]
    assert _state(hass, entry, "binary_sensor", "reboot_required").state == "on"

    entity = hass.data["entity_components"]["update"].get_entity(update.entity_id)
    notes = await entity.async_release_notes()
    assert notes.startswith("## IoX 6.0.5 → 6.1.2_33")
    assert "### 6.1.2_14" in notes


@pytest.mark.parametrize("platforms", [[Platform.UPDATE, Platform.BINARY_SENSOR]])
async def test_no_upgrade_state_means_no_reboot(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """IoX 6.1.2_33 sends no upgrade state after a clean start."""
    entry = init_integration
    stream = _use_stream(entry)
    stream._notify(EventStreamStatus.CONNECTED)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, entry, "binary_sensor", "reboot_required").state == "off"


async def test_notes_without_headings_are_shortened(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    from custom_components.udi_iox.update import _new_release_notes

    package = make_package_record("other", "1", "2", description="x" * 5000)
    assert len(_new_release_notes(package)) == 2001


@pytest.mark.parametrize("platforms", [[Platform.UPDATE, Platform.BINARY_SENSOR]])
async def test_upgrade_lifecycle(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """In progress, then a reboot is required, then the new version."""
    entry = init_integration
    root = entry.runtime_data.root

    async def _upgraded(self: Controller) -> dict:
        self._loaded.packages = {"isy": make_package_record("isy", "6.1.2_33")}
        return self._loaded.packages

    with patch.object(Controller, "refresh_packages", autospec=True) as refresh:
        _upgrade_event(entry, SystemUpgradeAction.ACTIVE)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert _update(hass, entry).attributes["in_progress"] is True

        refresh.side_effect = _upgraded
        _upgrade_event(entry, SystemUpgradeAction.REBOOT_REQUIRED)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, entry, "binary_sensor", "reboot_required").state == "on"
    update = _update(hass, entry)
    assert update.state == "off"
    assert update.attributes["in_progress"] is False
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, root.config.uuid), entry.entry_id
    )
    assert device.sw_version == "6.1.2_33"

    # The reboot: the controller reports its state again on reconnect.
    stream = _use_stream(entry)
    _upgrade_event(entry, SystemUpgradeAction.INACTIVE)
    with patch.object(Controller, "refresh_packages", autospec=True):
        stream._notify(EventStreamStatus.CONNECTED)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert _state(hass, entry, "binary_sensor", "reboot_required").state == "off"


@pytest.mark.parametrize("platforms", [[Platform.UPDATE, Platform.BINARY_SENSOR]])
async def test_replayed_upgrade_states_are_not_shown(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The controller replays its past states on connect; only the last
    one is current."""
    entry = init_integration
    stream = _use_stream(entry)
    progress = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: progress.append(
            event.data["new_state"].attributes.get("in_progress")
        ),
    )
    for action in (
        SystemUpgradeAction.ACTIVE,
        SystemUpgradeAction.INACTIVE,
        SystemUpgradeAction.AVAILABLE,
    ):
        _upgrade_event(entry, action)
    assert _state(hass, entry, "binary_sensor", "reboot_required").state == "unknown"

    with patch.object(Controller, "refresh_packages", autospec=True) as refresh:
        stream._notify(EventStreamStatus.CONNECTED)
        await hass.async_block_till_done(wait_background_tasks=True)
        refresh.assert_not_called()  # loaded during setup
        assert _state(hass, entry, "binary_sensor", "reboot_required").state == "off"

        stream._notify(EventStreamStatus.INITIALIZING)
        stream._notify(EventStreamStatus.SYNCING)
        stream._notify(EventStreamStatus.CONNECTED)
        await hass.async_block_till_done(wait_background_tasks=True)
        refresh.assert_called_once()
    assert True not in progress


async def test_package_refresh_retries(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The controller can answer with errors for a while after a boot."""
    with (
        patch(
            "custom_components.udi_iox.controller_events.PACKAGES_REFRESH_DELAYS",
            (0, 0, 0),
        ),
        patch.object(
            Controller,
            "refresh_packages",
            AsyncMock(side_effect=[HTTPError(500, "url"), TimeoutError, {}]),
        ) as refresh,
    ):
        _upgrade_event(init_integration, SystemUpgradeAction.AVAILABLE)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert refresh.await_count == 3


async def test_unload_cancels_package_refresh(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    events = init_integration.runtime_data.controller_events
    with patch.object(
        Controller, "refresh_packages", AsyncMock(side_effect=TimeoutError)
    ):
        _upgrade_event(init_integration, SystemUpgradeAction.AVAILABLE)
        task = events._packages_task
        await hass.async_block_till_done()
        events.stop()
        await hass.async_block_till_done()
    assert task.cancelled() or task.done()


# --- installing ---------------------------------------------------------


@pytest.fixture
def can_install() -> bool:
    return True


@pytest.fixture
def mock_config_entry(mock_config_entry, can_install, request) -> MockConfigEntry:
    """Turn the option on for tests that install."""
    if "install" in request.node.name:
        object.__setattr__(
            mock_config_entry,
            "options",
            {**mock_config_entry.options, CONF_ENABLE_UPGRADE: can_install},
        )
    return mock_config_entry


async def _install(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.services.async_call(
        "update",
        "install",
        {"entity_id": _update(hass, entry).entity_id},
        blocking=True,
    )


@pytest.mark.parametrize("can_install", [True, False])
async def test_install_is_opt_in(
    hass: HomeAssistant, init_integration: MockConfigEntry, can_install: bool
) -> None:
    features = _update(hass, init_integration).attributes["supported_features"]
    assert bool(features & UpdateEntityFeature.INSTALL) is can_install


async def test_install_shows_progress_until_the_controller_reports(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    with (
        patch.object(Controller, "upgrade_system", AsyncMock()) as upgrade,
        patch.object(Controller, "reboot", AsyncMock()) as reboot,
        patch.object(Controller, "refresh_packages", AsyncMock(return_value={})),
    ):
        await _install(hass, init_integration)
        upgrade.assert_awaited_once_with()
        assert _update(hass, init_integration).attributes["in_progress"] is True

        _upgrade_event(init_integration, SystemUpgradeAction.REBOOT_REQUIRED)
        await hass.async_block_till_done(wait_background_tasks=True)
        reboot.assert_not_called()
    assert _update(hass, init_integration).attributes["in_progress"] is False


@pytest.mark.parametrize(
    ("action", "message"),
    [
        (SystemUpgradeAction.ACTIVE, "already in progress"),
        (SystemUpgradeAction.REBOOT_REQUIRED, "Reboot the eisy"),
    ],
)
async def test_install_refused_by_state(
    hass: HomeAssistant, init_integration: MockConfigEntry, action: str, message: str
) -> None:
    with (
        patch.object(Controller, "refresh_packages", AsyncMock(return_value={})),
        patch.object(Controller, "upgrade_system", AsyncMock()) as upgrade,
    ):
        _upgrade_event(init_integration, action)
        await hass.async_block_till_done(wait_background_tasks=True)
        with pytest.raises(HomeAssistantError, match=message):
            await _install(hass, init_integration)
        upgrade.assert_not_called()
        init_integration.runtime_data.controller_events.stop()


@pytest.mark.parametrize(
    "packages",
    [{"isy": make_package_record("isy", "6.1.2_33", running_version="6.0.5")}],
)
async def test_install_refused_while_another_version_runs(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    with (
        patch.object(Controller, "upgrade_system", AsyncMock()) as upgrade,
        pytest.raises(HomeAssistantError, match="Reboot the eisy"),
    ):
        await _install(hass, init_integration)
    upgrade.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        ClientError("refused"),
        AuthError("rejected"),
        aiohttp.ClientError(),
        TimeoutError(),
    ],
)
async def test_install_failure_is_reported(
    hass: HomeAssistant, init_integration: MockConfigEntry, error: Exception
) -> None:
    with (
        patch.object(Controller, "upgrade_system", AsyncMock(side_effect=error)),
        pytest.raises(HomeAssistantError, match="Unable to start the upgrade"),
    ):
        await _install(hass, init_integration)
    assert _update(hass, init_integration).attributes["in_progress"] is False


@pytest.mark.parametrize(
    ("confirmed", "limit"),
    [(False, UPGRADE_START_TIMEOUT), (True, UPGRADE_FINISH_TIMEOUT)],
)
async def test_install_without_a_result_stops_showing_progress(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    confirmed: bool,
    limit: int,
) -> None:
    with (
        patch.object(Controller, "upgrade_system", AsyncMock()),
        patch.object(Controller, "refresh_packages", AsyncMock(return_value={})),
    ):
        await _install(hass, init_integration)
        if confirmed:
            _upgrade_event(init_integration, SystemUpgradeAction.ACTIVE)
        for seconds, in_progress in ((limit - 10, True), (limit + 10, False)):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
            await hass.async_block_till_done(wait_background_tasks=True)
            attributes = _update(hass, init_integration).attributes
            assert attributes["in_progress"] is in_progress
    assert "hasn't reported the result" in caplog.text
