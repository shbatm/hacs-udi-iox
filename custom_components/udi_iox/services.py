"""IoX services: node command dispatch, program verbs, Z-Wave parameters."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

import homeassistant.helpers.config_validation as cv
import probatio
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.service import entity_service_call
from pyisyox import ProgramCommand
from pyisyox.constants import COMMAND_FRIENDLY_NAME

from .const import COMMAND_ERRORS, DOMAIN


class ISYService(StrEnum):
    """Store keys for Universal Devices IoX services."""

    SEND_PROGRAM_COMMAND = "send_program_command"
    SEND_NODE_COMMAND = "send_node_command"
    GET_NODE_COMMANDS = "get_node_commands"
    RENAME_NODE = "rename_node"
    SET_ZWAVE_PARAMETER = "set_zwave_parameter"
    GET_ZWAVE_PARAMETER = "get_zwave_parameter"


class ISYServiceArgument(StrEnum):
    """Store keys for Universal Devices IoX service arguments."""

    COMMAND = "command"
    VALUE = "value"
    PARAMETER = "parameter"
    SIZE = "size"
    NAME = "name"
    ADDRESS = "address"
    ISY = "isy"


# Domain-wide services
INTEGRATION_SERVICES = [
    ISYService.SEND_PROGRAM_COMMAND,
]


VALID_NODE_COMMANDS = [
    "beep",
    "brighten",
    "dim",
    "disable",
    "enable",
    "fade_down",
    "fade_stop",
    "fade_up",
    "fast_off",
    "fast_on",
    "query",
]
VALID_PROGRAM_COMMANDS = [member.name.lower() for member in ProgramCommand]
FOLDER_COMMANDS = frozenset({"run", "stop", "enable", "disable"})


def _valid_iox_command(value: Any) -> str:
    """Validate the command id is one pyisyox knows about."""
    cmd = str(value).upper()
    if cmd in COMMAND_FRIENDLY_NAME:
        return cmd
    raise probatio.Invalid(f"Unknown IoX command: {value!r}")


SCHEMA_GROUP = "name-address"

SERVICE_SEND_NODE_COMMAND_SCHEMA = {
    probatio.Required(ISYServiceArgument.COMMAND): probatio.In(VALID_NODE_COMMANDS)
}

SERVICE_RENAME_NODE_SCHEMA = {probatio.Required(ISYServiceArgument.NAME): cv.string}

SERVICE_SET_ZWAVE_PARAMETER_SCHEMA = {
    probatio.Required(ISYServiceArgument.PARAMETER): probatio.All(
        probatio.Coerce(int), probatio.Range(min=1)
    ),
    probatio.Required(ISYServiceArgument.VALUE): probatio.Coerce(int),
    # ``select`` selectors hand the value back as a string ("1" / "2" /
    # "4"); coerce before the membership check so the schema accepts
    # both the UI's string form and an int from YAML / scripts.
    probatio.Required(ISYServiceArgument.SIZE): probatio.All(
        probatio.Coerce(int), probatio.In((1, 2, 4))
    ),
}

SERVICE_GET_ZWAVE_PARAMETER_SCHEMA = {
    probatio.Required(ISYServiceArgument.PARAMETER): probatio.All(
        probatio.Coerce(int), probatio.Range(min=1)
    ),
}

SERVICE_SEND_PROGRAM_COMMAND_SCHEMA = probatio.All(
    probatio.AtLeastOne(ISYServiceArgument.ADDRESS, ISYServiceArgument.NAME),
    probatio.Schema(
        {
            probatio.Exclusive(ISYServiceArgument.NAME, SCHEMA_GROUP): cv.string,
            probatio.Exclusive(ISYServiceArgument.ADDRESS, SCHEMA_GROUP): cv.string,
            probatio.Required(ISYServiceArgument.COMMAND): probatio.In(
                VALID_PROGRAM_COMMANDS
            ),
            probatio.Optional(ISYServiceArgument.ISY): cv.string,
        }
    ),
)


def async_get_entities(
    hass: HomeAssistant, supports: str | None = None
) -> dict[str, Entity]:
    """All udi_iox entities, optionally narrowed to those exposing
    ``supports`` (so node-only services skip scene/group entities)."""
    entities: dict[str, Entity] = {}
    for platform in async_get_platforms(hass, DOMAIN):
        entities.update(platform.entities)
    if supports is None:
        return entities
    return {
        entity_id: entity
        for entity_id, entity in entities.items()
        if hasattr(entity, supports)
    }


def _select_isy_data(hass: HomeAssistant, isy_name: str | None):
    """Yield (entry, isy_data) tuples for the targeted controller(s)."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        isy_data = entry.runtime_data
        if isy_data is None:
            continue
        if isy_name and isy_name != isy_data.uuid:
            continue
        yield entry, isy_data


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the domain-wide IoX services."""
    existing_services = hass.services.async_services().get(DOMAIN)
    if existing_services and any(
        service in INTEGRATION_SERVICES for service in existing_services
    ):
        return

    async def async_send_program_command(call: ServiceCall) -> None:
        """Send a verb to a program or folder by id or name.

        Id wins over name; name lookup is exact-match (programs before
        folders). Folder targets are restricted to ``FOLDER_COMMANDS``.
        """
        address = call.data.get(ISYServiceArgument.ADDRESS)
        name = call.data.get(ISYServiceArgument.NAME)
        command = call.data[ISYServiceArgument.COMMAND]
        isy_name = call.data.get(ISYServiceArgument.ISY)

        targeted = list(_select_isy_data(hass, isy_name))
        if not targeted:
            raise ServiceValidationError(f"No IoX controller matched isy={isy_name!r}")

        for _, isy_data in targeted:
            controller = isy_data.root
            programs = controller.programs
            folders = controller.program_folders

            target = None
            if address is not None:
                program_id = str(address)
                target = programs.get(program_id) or folders.get(program_id)
                if target is None:
                    raise ServiceValidationError(
                        f"No program or folder with id {address!r} on this controller"
                    )
            else:
                target = next(
                    (p for p in programs.values() if p.name == name),
                    None,
                ) or next(
                    (f for f in folders.values() if f.name == name),
                    None,
                )
                if target is None:
                    raise ServiceValidationError(
                        f"No program or folder named {name!r} on this controller"
                    )

            if target.address in folders and command not in FOLDER_COMMANDS:
                raise ServiceValidationError(
                    f"Folder {target.address} does not support command {command!r}"
                )

            try:
                await getattr(target, command)()
            except COMMAND_ERRORS as err:
                raise HomeAssistantError(
                    f"Unable to send {command!r} to {target.name}: {err}"
                ) from err

    hass.services.async_register(
        domain=DOMAIN,
        service=ISYService.SEND_PROGRAM_COMMAND,
        service_func=async_send_program_command,
        schema=SERVICE_SEND_PROGRAM_COMMAND_SCHEMA,
    )

    async def _async_send_node_command(call: ServiceCall) -> None:
        await entity_service_call(
            hass,
            async_get_entities(hass, supports="async_send_node_command"),
            "async_send_node_command",
            call,
        )

    hass.services.async_register(
        domain=DOMAIN,
        service=ISYService.SEND_NODE_COMMAND,
        schema=cv.make_entity_service_schema(SERVICE_SEND_NODE_COMMAND_SCHEMA),
        service_func=_async_send_node_command,
    )

    async def _async_get_node_commands(call: ServiceCall) -> ServiceResponse:
        return await entity_service_call(
            hass,
            async_get_entities(hass, supports="async_get_node_commands"),
            "async_get_node_commands",
            call,
        )

    hass.services.async_register(
        domain=DOMAIN,
        service=ISYService.GET_NODE_COMMANDS,
        schema=cv.make_entity_service_schema({}),
        service_func=_async_get_node_commands,
        supports_response=SupportsResponse.ONLY,
    )

    async def _async_rename_node(call: ServiceCall) -> None:
        await entity_service_call(
            hass,
            async_get_entities(hass, supports="async_rename_node"),
            "async_rename_node",
            call,
        )

    hass.services.async_register(
        domain=DOMAIN,
        service=ISYService.RENAME_NODE,
        schema=cv.make_entity_service_schema(SERVICE_RENAME_NODE_SCHEMA),
        service_func=_async_rename_node,
    )

    async def _async_set_zwave_parameter(call: ServiceCall) -> None:
        await entity_service_call(
            hass,
            async_get_entities(hass, supports="async_set_zwave_parameter"),
            "async_set_zwave_parameter",
            call,
        )

    hass.services.async_register(
        domain=DOMAIN,
        service=ISYService.SET_ZWAVE_PARAMETER,
        schema=cv.make_entity_service_schema(SERVICE_SET_ZWAVE_PARAMETER_SCHEMA),
        service_func=_async_set_zwave_parameter,
    )

    async def _async_get_zwave_parameter(call: ServiceCall) -> ServiceResponse:
        return await entity_service_call(
            hass,
            async_get_entities(hass, supports="async_get_zwave_parameter"),
            "async_get_zwave_parameter",
            call,
        )

    hass.services.async_register(
        domain=DOMAIN,
        service=ISYService.GET_ZWAVE_PARAMETER,
        schema=cv.make_entity_service_schema(SERVICE_GET_ZWAVE_PARAMETER_SCHEMA),
        service_func=_async_get_zwave_parameter,
        supports_response=SupportsResponse.OPTIONAL,
    )
