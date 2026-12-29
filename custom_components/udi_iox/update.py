"""Update entity for the eisy's system packages."""

from __future__ import annotations

import html
import re
from typing import Any

from aiohttp import ClientError as AiohttpClientError
from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyisyox import AuthError, ClientError, PackageRecord, SystemUpgradeAction
from pyisyox.client import IOX_PACKAGE

from .const import (
    CONF_ENABLE_UPGRADE,
    DEFAULT_ENABLE_UPGRADE,
    SYSTEM_UPDATE_UNIQUE_ID_SUFFIX,
)
from .entity import ISYSystemEntity
from .models import IsyConfigEntry, IsyData

PARALLEL_UPDATES = 0

PACKAGE_NAMES = {
    IOX_PACKAGE: "IoX",
    "eisyui": "eisy-ui",
    "iox_matter_bridge": "Matter bridge",
    "pg3x": "PG3x",
    "udx": "UDX",
}

#: Notes shown for a package whose notes have no version headings.
_MAX_UNVERSIONED_NOTES = 2000

_HEADING = re.compile(
    r"^\s*(?:release notes for:?|version)\s+(?P<version>\d[\w.]*)(?P<rest>[^\n]*)$",
    re.IGNORECASE | re.MULTILINE,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IsyConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the IoX update entity."""
    async_add_entities(
        [
            ISYSystemUpdateEntity(
                entry.runtime_data,
                can_install=entry.options.get(
                    CONF_ENABLE_UPGRADE, DEFAULT_ENABLE_UPGRADE
                ),
            )
        ]
    )


def _version_key(version: str) -> tuple[int, ...]:
    """Sortable form of a package version such as ``6.1.2_18``.

    Stops at the first part that isn't a number, so ``2.1.0_beta4`` sorts
    like ``2.1.0``.
    """
    parts: list[int] = []
    for part in re.split(r"[._]", version):
        if not part.isdigit():
            break
        parts.append(int(part))
    return tuple(parts)


def _plain_text(notes: str) -> str:
    """Drop the HTML some packages mix into their notes."""
    text = re.sub(r"<br\s*/?>", "", notes, flags=re.IGNORECASE)
    return html.unescape(re.sub(r"</?[a-z][^>]*>", "", text, flags=re.IGNORECASE))


def _new_release_notes(package: PackageRecord) -> str:
    """Markdown notes of every release newer than the installed one.

    The controller sends the package's full history, newest first.
    """
    text = _plain_text(package.description)
    headings = list(_HEADING.finditer(text))
    if not headings:
        notes = text.strip()
        if len(notes) > _MAX_UNVERSIONED_NOTES:
            notes = f"{notes[:_MAX_UNVERSIONED_NOTES].rstrip()}…"
        return html.escape(notes, quote=False)

    installed = _version_key(_running(package))
    sections: list[str] = []
    for index, heading in enumerate(headings):
        if _version_key(heading["version"]) <= installed:
            break
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        title = f"{heading['version']}{heading['rest'].rstrip(' :')}"
        body = html.escape(text[heading.end() : end].strip(), quote=False)
        sections.append(f"### {title}\n\n{body}")
    return "\n\n".join(sections)


class ISYSystemUpdateEntity(ISYSystemEntity, UpdateEntity):
    """Pending upgrade of the eisy.

    One upgrade installs every package, so this is one entity: it shows the
    IoX version and mentions the other packages.
    """

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = (
        UpdateEntityFeature.PROGRESS | UpdateEntityFeature.RELEASE_NOTES
    )
    _attr_title = "IoX"

    def __init__(self, isy_data: IsyData, *, can_install: bool = False) -> None:
        """Initialize the update entity.

        ``can_install`` is an option the user has to turn on.
        """
        super().__init__(isy_data, SYSTEM_UPDATE_UNIQUE_ID_SUFFIX)
        if can_install:
            self._attr_supported_features |= UpdateEntityFeature.INSTALL
        self._update_attrs()

    @property
    def _pending(self) -> list[PackageRecord]:
        """Packages with an update or an unfinished one, IoX first."""
        return sorted(
            (
                p
                for p in self._isy_data.root.packages.values()
                if p.update_available or not p.is_running
            ),
            key=lambda package: (package.name != IOX_PACKAGE, package.name),
        )

    @property
    def in_progress(self) -> bool:
        """Whether the controller is upgrading.

        Read live, because Home Assistant resets ``_attr_in_progress`` when
        ``async_install`` returns, long before the upgrade is done.
        """
        action = self._isy_data.controller_events.upgrade_action
        return action == SystemUpgradeAction.ACTIVE

    @callback
    def _update_attrs(self) -> None:
        packages = self._isy_data.root.packages
        self._attr_release_summary = None
        if (iox := packages.get(IOX_PACKAGE)) is None:
            self._attr_installed_version = None
            self._attr_latest_version = None
            return

        self._attr_installed_version = _running(iox)
        self._attr_latest_version = iox.available_version or iox.current_version
        if not iox.is_running:
            self._attr_release_summary = (
                f"The eisy installed {iox.current_version}, but still runs "
                f"{iox.running_version}. Reboot it to finish the upgrade."
            )
            return
        others = [package for package in self._pending if package is not iox]
        if not others:
            return
        self._attr_release_summary = "Also updates " + ", ".join(
            f"{_name(package)} to {package.available_version}" for package in others
        )
        if not iox.update_available:
            # The version has to differ for the update to show, and has to
            # change with each new one for "skip" to work.
            self._attr_latest_version = " + ".join(
                [
                    iox.current_version,
                    *(f"{_name(p)} {p.available_version}" for p in others),
                ]
            )

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        """The controller already decided; ``6.1.2_33`` can't be compared here."""
        return latest_version != installed_version

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Start the upgrade. Never reboots; the user decides when to.

        Home Assistant itself refuses this while ``in_progress`` is on.
        """
        events = self._isy_data.controller_events
        if events.reboot_required:
            raise HomeAssistantError(
                "Reboot the eisy to finish the previous upgrade first"
            )
        try:
            await self._isy_data.root.upgrade_system()
        except (AiohttpClientError, AuthError, ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                f"Unable to start the upgrade on the eisy: {err}"
            ) from err
        events.upgrade_requested()

    async def async_release_notes(self) -> str | None:
        """Notes of every package that would be upgraded."""
        return (
            "\n\n".join(
                f"## {_name(package)} {_running(package)} → "
                f"{package.available_version or package.current_version}\n\n"
                f"{_new_release_notes(package)}".strip()
                for package in self._pending
            )
            or None
        )


def _running(package: PackageRecord) -> str:
    """Version in use, which an unfinished upgrade leaves behind."""
    if package.is_running or package.running_version is None:
        return package.current_version
    return package.running_version


def _name(package: PackageRecord) -> str:
    return PACKAGE_NAMES.get(package.name, package.name)
