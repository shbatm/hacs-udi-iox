"""Direct tests for udi_iox setup-entry error paths and shutdown wiring."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from pyisyox import AuthError, ClientError, HTTPError
from pyisyox.testing import make_package_record
from pytest_homeassistant.common import MockConfigEntry

from custom_components.udi_iox import async_setup_entry
from custom_components.udi_iox.const import DOMAIN


def _entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "http://eisy.local:8080",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "password",
        },
        title="eisy.local",
        unique_id="aa:bb:cc:dd:ee:ff",
    )


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (TimeoutError("slow"), ConfigEntryNotReady),
        (AuthError("login failed: HTTP 401"), ConfigEntryAuthFailed),
        (HTTPError(503, "https://eisy.local/api/config"), ConfigEntryNotReady),
        (ClientError("invalid JSON"), ConfigEntryNotReady),
        (aiohttp.ClientConnectionError("down"), ConfigEntryNotReady),
    ],
)
async def test_async_setup_entry_translates_connect_errors(
    hass: HomeAssistant, raised: Exception, expected: type[Exception]
) -> None:
    """Each connect-time exception maps to the right HA exception type
    so HA can decide between retry vs. reauth, and the controller's
    session is closed."""
    entry = _entry()
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.udi_iox.Controller.connect",
            new=AsyncMock(side_effect=raised),
        ),
        patch("custom_components.udi_iox.Controller.stop", new=AsyncMock()) as stop,
        pytest.raises(expected),
    ):
        await async_setup_entry(hass, entry)
    stop.assert_awaited_once()


@pytest.mark.parametrize(
    ("raised", "state", "reauth_flows"),
    [
        (AuthError("rejected"), ConfigEntryState.SETUP_ERROR, 1),
        (aiohttp.ClientConnectionError("down"), ConfigEntryState.SETUP_RETRY, 0),
    ],
)
async def test_setup_failure_starts_reauth_or_retries(
    hass: HomeAssistant, raised: Exception, state: ConfigEntryState, reauth_flows: int
) -> None:
    """A rejected login asks for new credentials; an unreachable
    controller is retried."""
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(
        "custom_components.udi_iox.Controller.connect",
        new=AsyncMock(side_effect=raised),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is state
    assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == (
        reauth_flows
    )


async def test_shutdown_handler_stops_controller(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """The ``HOMEASSISTANT_STOP`` listener fires ``controller.stop()``
    on shutdown."""
    from pyisyox import Controller

    with patch.object(Controller, "stop", new=AsyncMock(return_value=None)) as stop:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        stop.assert_awaited()


@pytest.mark.parametrize("platforms", [[Platform.LIGHT, Platform.SWITCH]])
async def test_async_remove_config_entry_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Live node devices and the hub can't be removed; a device the
    controller no longer has can."""
    from homeassistant.helpers import device_registry as dr

    from custom_components.udi_iox import async_remove_config_entry_device

    registry = dr.async_get(hass)
    entry = init_integration
    uuid = entry.runtime_data.root.config.uuid
    hub = registry.async_get_device_by_identifier((DOMAIN, uuid), entry.entry_id)
    node = registry.async_get_device_by_identifier(
        (DOMAIN, f"{uuid}_AA AA AA 1"), entry.entry_id
    )
    assert hub is not None
    assert node is not None
    stale = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{uuid}_ZZ ZZ ZZ 1")},
    )

    assert await async_remove_config_entry_device(hass, entry, hub) is False
    assert await async_remove_config_entry_device(hass, entry, node) is False
    assert await async_remove_config_entry_device(hass, entry, stale) is True


@pytest.mark.parametrize("platforms", [[Platform.LIGHT, Platform.SWITCH]])
async def test_setup_removes_stale_devices(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A device for a node removed from the controller is dropped on the
    next setup; live devices survive."""
    from homeassistant.helpers import device_registry as dr

    from custom_components.udi_iox.util import _async_cleanup_registry_entries

    registry = dr.async_get(hass)
    entry = init_integration
    uuid = entry.runtime_data.root.config.uuid
    before = {d.id for d in dr.async_entries_for_config_entry(registry, entry.entry_id)}
    stale = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{uuid}_ZZ ZZ ZZ 1")},
    )

    _async_cleanup_registry_entries(hass, entry)

    after = {d.id for d in dr.async_entries_for_config_entry(registry, entry.entry_id)}
    assert after == before
    assert registry.async_get(stale.id) is None


async def test_programs_stay_without_a_saved_option(
    hass: HomeAssistant, populated_controller
) -> None:
    """Programs are off by default for new entries only."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "https://eisy.local:443",
            CONF_USERNAME: "me@example.com",
            CONF_PASSWORD: "password",
        },
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.udi_iox.Controller", return_value=populated_controller
        ),
        patch("pyisyox.Controller.connect", new=AsyncMock(return_value=None)),
        patch("pyisyox.Controller.stop", new=AsyncMock(return_value=None)),
        patch("custom_components.udi_iox.PLATFORMS", []),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.runtime_data.program_devices


async def test_enable_programs_false_gates_legacy_and_device_programs(
    hass: HomeAssistant,
    populated_controller,
) -> None:
    """CONF_ENABLE_PROGRAMS=False must gate BOTH the legacy
    ``HA.<platform>/`` virtual entities (``runtime_data.programs``) AND
    the program-as-device fan-out (``runtime_data.program_devices``).

    ``populated_controller`` seeds both kinds — ``HA.switch/Movie Mode``
    (legacy) and ``Lighting/Sunset Lights`` (device fan-out) — so an
    all-empty assertion is non-vacuous.
    """
    from custom_components.udi_iox.const import (
        CONF_ENABLE_NETWORKING,
        CONF_ENABLE_PROGRAMS,
        CONF_ENABLE_VARIABLES,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "http://eisy.local:8080",
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "password",
        },
        options={
            CONF_ENABLE_PROGRAMS: False,
            CONF_ENABLE_VARIABLES: True,
            CONF_ENABLE_NETWORKING: True,
        },
        title="eisy.local",
        unique_id="aa:bb:cc:dd:ee:ff",
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.udi_iox.Controller",
            return_value=populated_controller,
        ),
        patch("pyisyox.Controller.connect", new=AsyncMock(return_value=None)),
        patch("pyisyox.Controller.stop", new=AsyncMock(return_value=None)),
        patch("custom_components.udi_iox.PLATFORMS", []),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    data = entry.runtime_data
    assert data.program_devices == []
    assert all(progs == [] for progs in data.programs.values())


async def test_link_parent_devices(hass: HomeAssistant) -> None:
    """Plugin children link to their controller's registry device, everything
    else to the hub; a parent missing from ``devices`` falls back to the hub."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers.device_registry import DeviceInfo

    from custom_components.udi_iox import _async_link_parent_devices
    from custom_components.udi_iox.models import IsyData

    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    hub = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "uuid")}
    )

    isy_data = IsyData()
    isy_data.devices = {
        key: DeviceInfo(identifiers={(DOMAIN, f"uuid_{key}")}, name=key)
        for key in ("controller", "child", "orphan", "program_1")
    }
    isy_data.device_parents = {"child": "controller", "orphan": "ignored"}

    _async_link_parent_devices(hass, entry, isy_data, hub.id)

    controller = registry.async_get_device_by_identifier(
        (DOMAIN, "uuid_controller"), entry.entry_id
    )
    assert controller is not None
    assert controller.via_device_id == hub.id
    devices = isy_data.devices
    assert devices["controller"].via_device_id == hub.id
    assert devices["child"].via_device_id == controller.id
    assert devices["orphan"].via_device_id == hub.id
    assert devices["program_1"].via_device_id == hub.id


@pytest.mark.parametrize("platforms", [[Platform.LIGHT, Platform.SWITCH]])
async def test_setup_links_devices_to_hub(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """After setup every non-hub device links to the eisy hub."""
    from homeassistant.helpers import device_registry as dr

    registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(registry, init_integration.entry_id)
    uuid = init_integration.runtime_data.root.config.uuid
    hub = registry.async_get_device_by_identifier(
        (DOMAIN, uuid), init_integration.entry_id
    )
    assert hub is not None
    children = [d for d in devices if d.id != hub.id]
    assert children
    assert all(d.via_device_id == hub.id for d in children)


async def test_devices_show_the_iox_version(
    hass: HomeAssistant, populated_controller
) -> None:
    """The eisy and its service devices show the IoX version, not the
    eisy-ui version from ``/api/config``."""
    from homeassistant.helpers import device_registry as dr

    loaded = populated_controller._loaded
    loaded.config = replace(loaded.config, version="1.4.13")
    loaded.packages = {"isy": make_package_record("isy", "6.1.2_18")}
    entry = _entry()
    entry.add_to_hass(hass)
    with (
        patch(
            "custom_components.udi_iox.Controller", return_value=populated_controller
        ),
        patch("pyisyox.Controller.connect", new=AsyncMock(return_value=None)),
        patch("pyisyox.Controller.stop", new=AsyncMock(return_value=None)),
        patch("custom_components.udi_iox.PLATFORMS", [Platform.NUMBER]),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    versions = {
        device.sw_version
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        if device.sw_version
    }
    assert versions == {"6.1.2_18"}
