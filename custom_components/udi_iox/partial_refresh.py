"""Follow changes on the controller without reloading the whole entry.

Edited scenes and programs are read again, and their entities updated. When
entities would have to be added, removed or renamed, or the read keeps
failing, the Repair issue asks for a reload. A second issue lists the programs
that the controller couldn't load.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from pyisyox import NodeLifecycleEvent, ProgramStatusEvent

from .const import (
    COMMAND_ERRORS,
    CONF_ENABLE_PROGRAMS,
    CONF_IGNORE_STRING,
    CONF_SENSOR_STRING,
    DEFAULT_IGNORE_STRING,
    DEFAULT_SENSOR_STRING,
    DOMAIN,
    LEGACY_ENABLE_PROGRAMS,
)
from .helpers import _categorize_all_programs, _categorize_groups
from .models import IsyData

if TYPE_CHECKING:
    from .models import IsyConfigEntry

_LOGGER = logging.getLogger(__name__)

ISSUE_PROGRAMS_NOT_LOADED = "programs_not_loaded"

#: One edit can send many events, so wait until they stop.
SETTLE_SECONDS = 3

#: Seconds before each attempt. The controller can be busy or restarting.
ATTEMPT_DELAYS = (0, 10, 60)


class PartialRefresh:
    """Reads scenes or programs again after they changed."""

    def __init__(
        self, hass: HomeAssistant, entry: IsyConfigEntry, isy_data: IsyData
    ) -> None:
        """Start following the controller."""
        self._hass = hass
        self._entry = entry
        self._isy_data = isy_data
        self._events = isy_data.controller_events
        self._ignore = entry.options.get(CONF_IGNORE_STRING, DEFAULT_IGNORE_STRING)
        self._sensor = entry.options.get(CONF_SENSOR_STRING, DEFAULT_SENSOR_STRING)
        #: Refreshes to run once the events have settled, and those due now.
        self._waiting: set[Callable[[], Awaitable[None]]] = set()
        self._due: set[Callable[[], Awaitable[None]]] = set()
        self._timer: Callable[[], None] | None = None
        self._task: asyncio.Task[None] | None = None

        self._unsubscribe = [self._events.subscribe_lifecycle(self._on_lifecycle)]
        if entry.options.get(CONF_ENABLE_PROGRAMS, LEGACY_ENABLE_PROGRAMS):
            self._unsubscribe.append(
                isy_data.root.add_programs_changed_listener(self._on_programs_changed)
            )
            self._unsubscribe.append(
                isy_data.root.add_program_status_listener(self._on_program_status)
            )
            self._update_not_loaded_issue()

    @callback
    def stop(self) -> None:
        """Stop following. The entry cancels a refresh that is running."""
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        self._cancel_timer()
        ir.async_delete_issue(self._hass, DOMAIN, self._not_loaded_issue_id)

    @property
    def _not_loaded_issue_id(self) -> str:
        return f"{ISSUE_PROGRAMS_NOT_LOADED}.{self._entry.entry_id}"

    @callback
    def _update_not_loaded_issue(self) -> None:
        """List the programs with entities that the controller couldn't load."""
        existing = self._isy_data.root.programs
        programs = [
            program
            for program in self._isy_data.all_programs
            if not program.loaded and program.address in existing
        ]
        if not programs:
            ir.async_delete_issue(self._hass, DOMAIN, self._not_loaded_issue_id)
            return
        # Names aren't unique: an imported copy keeps the name of the original.
        names = sorted(
            {
                f"{program.path or program.name} ({program.address})"
                for program in programs
            }
        )
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            self._not_loaded_issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PROGRAMS_NOT_LOADED,
            translation_placeholders={
                "title": self._entry.title,
                "programs": "\n".join(f"- {name}" for name in names),
            },
        )

    @callback
    def _on_program_status(self, _event: ProgramStatusEvent) -> None:
        self._update_not_loaded_issue()

    @callback
    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None

    @callback
    def _on_lifecycle(self, event: NodeLifecycleEvent) -> None:
        if event.changes_scene:
            self._schedule(self._refresh_scenes)

    @callback
    def _on_programs_changed(self) -> None:
        self._schedule(self._refresh_programs)

    @callback
    def _schedule(self, refresh: Callable[[], Awaitable[None]]) -> None:
        self._waiting.add(refresh)
        self._cancel_timer()
        self._timer = async_call_later(self._hass, SETTLE_SECONDS, self._settled)

    @callback
    def _settled(self, _now: datetime) -> None:
        self._timer = None
        self._due |= self._waiting
        self._waiting.clear()
        if self._task is None or self._task.done():
            self._task = self._entry.async_create_background_task(
                self._hass, self._async_run(), "udi_iox partial refresh"
            )

    async def _async_run(self) -> None:
        """Run what is due, including what becomes due meanwhile."""
        while self._due:
            await self._due.pop()()

    async def _attempt[T](self, read: Callable[[], Awaitable[T]]) -> T | None:
        """Read from the controller, or return ``None`` if it keeps failing."""
        for delay in ATTEMPT_DELAYS:
            await asyncio.sleep(delay)
            try:
                return await read()
            except COMMAND_ERRORS as err:
                _LOGGER.debug("Unable to read changes from the eisy: %s", err)
        return None

    async def _refresh_scenes(self) -> None:
        result = await self._attempt(self._isy_data.root.refresh_nodes)
        if result is None:
            self._events.raise_reload_repair("Scene changed", "(controller)")
            return
        fresh = IsyData()
        groups = self._isy_data.root.groups
        _categorize_groups(fresh, self._isy_data.root, self._ignore, self._sensor)
        before, after = self._isy_data.scene_kinds, fresh.scene_kinds
        for address, kind in before.items():
            if after.get(address, kind) != kind:
                self._events.raise_reload_repair(
                    "Scene type changed", groups[address].name
                )
                break
        self._events.notify_refreshed(result.groups.changed)

    async def _refresh_programs(self) -> None:
        result = await self._attempt(self._isy_data.root.refresh_programs)
        if result is None:
            self._events.raise_reload_repair(programs=True)
            return
        fresh = IsyData()
        _categorize_all_programs(fresh, self._isy_data.root.programs, self._ignore)
        renamed = {
            address
            for address, fields in result.programs.changed.items()
            if "name" in fields
        }
        if fresh.program_keys != self._isy_data.program_keys or any(
            program.address in renamed for program in self._isy_data.program_devices
        ):
            self._events.raise_reload_repair(programs=True)
        self._events.notify_refreshed(result.programs.changed)
        self._update_not_loaded_issue()
