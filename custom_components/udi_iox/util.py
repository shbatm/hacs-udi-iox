"""ISY utils."""

from __future__ import annotations

import homeassistant.helpers.device_registry as dr
import homeassistant.helpers.entity_registry as er
from homeassistant.core import HomeAssistant, callback

from .const import _LOGGER, DOMAIN
from .models import IsyConfigEntry


def _current_device_identifiers(entry: IsyConfigEntry) -> set[tuple[str, str]]:
    """Identifiers of every device the entry currently provides: the hub
    plus each ``DeviceInfo`` in ``runtime_data.devices``."""
    isy_data = entry.runtime_data
    identifiers: set[tuple[str, str]] = {(DOMAIN, isy_data.uuid)}
    for info in isy_data.devices.values():
        if isinstance(info.identifiers, set):
            identifiers.update(info.identifiers)
    return identifiers


@callback
def _async_cleanup_registry_entries(hass: HomeAssistant, entry: IsyConfigEntry) -> None:
    """Remove extra entities and devices that are no longer part of the
    integration."""
    _async_cleanup_entities(hass, entry)
    _async_cleanup_devices(hass, entry)


@callback
def _async_cleanup_devices(hass: HomeAssistant, entry: IsyConfigEntry) -> None:
    """Remove the entry's devices that are no longer on the controller.

    Entity cleanup alone leaves an empty device behind when a node is
    removed (or ignored) on the controller.
    """
    device_registry = dr.async_get(hass)
    current = _current_device_identifiers(entry)
    stale = [
        device
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
        if not device.identifiers & current
    ]
    for device in stale:
        device_registry.async_remove_device(device.id)
    if stale:
        _LOGGER.debug(
            "Cleaning up ISY devices: removed %s stale devices for config entry %s",
            len(stale),
            entry.entry_id,
        )


@callback
def _async_cleanup_entities(hass: HomeAssistant, entry: IsyConfigEntry) -> None:
    """Remove extra entities that are no longer part of the integration."""
    entity_registry = er.async_get(hass)
    isy_data = entry.runtime_data

    existing_entries = er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    )
    entities = {
        (entity.domain, entity.unique_id): entity.entity_id
        for entity in existing_entries
    }

    extra_entities = set(entities.keys()).difference(isy_data.unique_ids)
    if not extra_entities:
        return

    for entity in extra_entities:
        if entity_registry.async_is_registered(entities[entity]):
            entity_registry.async_remove(entities[entity])

    _LOGGER.debug(
        ("Cleaning up ISY entities: removed %s extra entities for config entry %s: %s"),
        len(extra_entities),
        entry.entry_id,
        extra_entities,
    )
