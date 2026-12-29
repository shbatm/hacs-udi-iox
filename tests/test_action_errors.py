"""Every way a command can fail reaches the user as a HomeAssistantError."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from homeassistant.exceptions import HomeAssistantError
from pyisyox import AuthError, ClientError, HTTPError, NodeCommandError

from custom_components.udi_iox.entity import ISYGroupEntity, ISYNodeEntity
from custom_components.udi_iox.light import ISYGroupLightEntity, ISYLightEntity
from custom_components.udi_iox.lock import ISYLockEntity
from custom_components.udi_iox.select import RAMP_RATE_OPTIONS, ISYRampRateSelectEntity
from custom_components.udi_iox.switch import ISYSwitchEntity

ERRORS = [
    NodeCommandError("refused"),
    ClientError("bad response"),
    HTTPError(503, "url"),
    AuthError("login failed"),
    aiohttp.ClientConnectionError("unreachable"),
    TimeoutError("timed out"),
]


def _entity(cls: type, error: Exception | None = None):
    """An entity whose node fails every command with ``error``."""
    entity = object.__new__(cls)
    command = AsyncMock(side_effect=error)
    entity._node = MagicMock(
        address="1 2 3 1",
        send_command=command,
        rename=command,
        set_ramp_rate=command,
        secure_lock=command,
    )
    return entity, command


ACTIONS = [
    (ISYLightEntity, "async_turn_off", ()),
    (ISYGroupLightEntity, "async_turn_on", ()),
    (ISYGroupLightEntity, "async_turn_off", ()),
    (ISYSwitchEntity, "async_turn_on", ()),
    (ISYLockEntity, "async_lock", ()),
    (ISYRampRateSelectEntity, "async_select_option", (RAMP_RATE_OPTIONS[3],)),
    (ISYNodeEntity, "async_rename_node", ("New",)),
    (ISYGroupEntity, "async_rename_node", ("New",)),
]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize(("cls", "method", "args"), ACTIONS)
async def test_command_errors_are_translated(
    cls: type, method: str, args: tuple, error: Exception
) -> None:
    entity, _ = _entity(cls, error)
    with pytest.raises(HomeAssistantError, match=str(error)):
        await getattr(entity, method)(*args)


@pytest.mark.parametrize(
    ("method", "command"), [("async_turn_on", "DON"), ("async_turn_off", "DOF")]
)
async def test_scene_light_sends_its_command(method: str, command: str) -> None:
    entity, send = _entity(ISYGroupLightEntity)
    await getattr(entity, method)()
    send.assert_awaited_once_with(command)


@pytest.mark.parametrize("on", [True, False])
def test_scene_light_is_on_with_any_member(on: bool) -> None:
    entity = object.__new__(ISYGroupLightEntity)
    entity._node = SimpleNamespace(group_any_on=on)
    assert entity.is_on is on
