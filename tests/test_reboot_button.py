"""Tests for the button that reboots the eisy."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.const import ATTR_ENTITY_ID, EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pyisyox import AuthError, ClientError, Controller, SystemUpgradeAction
from pytest_homeassistant.common import MockConfigEntry

from custom_components.udi_iox.const import DOMAIN


@pytest.fixture
def platforms() -> list[Platform]:
    return [Platform.BUTTON]


def _entry(hass: HomeAssistant, entry: MockConfigEntry) -> er.RegistryEntry:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        BUTTON_DOMAIN, DOMAIN, f"{entry.runtime_data.uuid}_reboot"
    )
    assert entity_id is not None
    return registry.async_get(entity_id)


async def _press(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: _entry(hass, entry).entity_id},
        blocking=True,
    )


async def test_disabled_by_default(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    button = _entry(hass, init_integration)
    assert button.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert button.entity_category is EntityCategory.CONFIG
    assert button.translation_key == "reboot"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_press_reboots(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    with patch.object(Controller, "reboot", AsyncMock()) as reboot:
        await _press(hass, init_integration)
    reboot.assert_awaited_once_with()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_press_is_refused_during_an_upgrade(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    init_integration.runtime_data.controller_events._upgrade_action = (
        SystemUpgradeAction.ACTIVE
    )
    with (
        patch.object(Controller, "reboot", AsyncMock()) as reboot,
        pytest.raises(HomeAssistantError, match="is upgrading"),
    ):
        await _press(hass, init_integration)
    reboot.assert_not_called()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    "error",
    [
        ClientError("refused"),
        AuthError("rejected"),
        aiohttp.ClientError(),
        TimeoutError(),
    ],
)
async def test_press_failure_is_reported(
    hass: HomeAssistant, init_integration: MockConfigEntry, error: Exception
) -> None:
    with (
        patch.object(Controller, "reboot", AsyncMock(side_effect=error)),
        pytest.raises(HomeAssistantError, match="Unable to reboot"),
    ):
        await _press(hass, init_integration)
