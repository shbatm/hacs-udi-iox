"""IoX controller event handlers + per-entity dispatch registry.

Single source of subscriptions to the controller event / lifecycle
streams. Entities don't touch the controller directly: they call
:meth:`IsyControllerEvents.subscribe_node` /
:meth:`subscribe_lifecycle` / :meth:`subscribe_variable`, which add
their callback to a registry keyed by ``(node_address, control_id)``,
all-lifecycle, or ``(var_type, var_id)``.

The two top-level listeners we register on the controller fan out to
those registries — O(1) per event regardless of how many entities
share the same address. (Naïvely, every entity calling
``controller.add_event_listener`` directly would force the controller
to call N listeners per event, which on a real eisy with 200+ entities
is enough to matter.)
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from xml.etree import ElementTree as ET

import homeassistant.helpers.device_registry as dr
import homeassistant.helpers.issue_registry as ir
from aiohttp import ClientError as AiohttpClientError
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from pyisyox import (
    AuthError,
    ClientError,
    Controller,
    ControllerNotConnectedError,
    Event,
    NodeLifecycleAction,
    NodeLifecycleEvent,
    ProgramStatusEvent,
    SystemEventControl,
    SystemUpgradeAction,
)
from pyisyox.client import IOX_PACKAGE
from pyisyox.constants import EventStreamStatus, SystemStatus

from .const import _LOGGER, DOMAIN
from .models import IsyData

ISSUE_LIFECYCLE_RELOAD = "lifecycle_reload_required"
#: Translation key of the same issue when programs changed.
ISSUE_PROGRAMS_RELOAD = "programs_reload_required"

#: Seconds to wait after a non-CONNECTED status before reporting entities
#: unavailable. The eisy emits a heartbeat every 30 s and pyisyox flags a
#: silent stream stale at 120 s; brief reconnects within ~30 s of that window
#: are common (TLS-renegotiate, brief Wi-Fi hiccup, controller-side
#: reload). Reconnection during the debounce cancels the unavailable
#: flip entirely so the user never sees the flicker. Reconnect itself
#: is reported instantly — recovering availability fast is always fine.
WS_UNAVAILABLE_DEBOUNCE_SECONDS = 90

#: Seconds to wait before each attempt to read the package list again. Right
#: after a boot the controller can still answer requests with errors.
PACKAGES_REFRESH_DELAYS = (0, 60, 300)

#: Seconds to show a requested upgrade as in progress before the controller
#: confirms it, and a confirmed one without any further report. An upgrade
#: that includes the operating system can take 2 hours.
UPGRADE_START_TIMEOUT = 5 * 60
UPGRADE_FINISH_TIMEOUT = 3 * 60 * 60

#: Per-property callback. Receives the raw ``Event`` from pyisyox.
NodeEventCallback = Callable[[Event], None]
#: Per-lifecycle callback. Receives the ``NodeLifecycleEvent``.
LifecycleCallback = Callable[[NodeLifecycleEvent], None]
#: Per-variable callback. Receives ``(value, init)`` extracted from the
#: ``<eventInfo><var ...>`` payload of a ``_1`` action=6/7 frame.
VariableEventCallback = Callable[[int | None, int | None], None]
#: Per-program callback. Receives the ``ProgramStatusEvent`` after
#: the matching ``ProgramRecord`` has been mutated in place.
ProgramEventCallback = Callable[[ProgramStatusEvent], None]
#: WS status callback. Receives the new connected flag (``True`` when the
#: event stream is up, ``False`` for every other status).
WsStatusCallback = Callable[[bool], None]
#: Raw stream status callback, called on every change without a debounce.
StreamStatusCallback = Callable[[], None]
#: Called when the upgrade state or the package list changed.
SystemUpdateCallback = Callable[[], None]

# Action codes carried inside a ``SystemEventControl.TRIGGER`` (``_1``)
# frame. pyisyox 6.0.0a2 keeps these private to the dispatcher — we
# duplicate them here only to disambiguate the variable / program
# branches of the system-event stream that the consumer also processes
# (`"6"` = variable value change, `"7"` = variable init change,
# `"0"` = program status).
_VAR_VALUE_ACTION = "6"
_VAR_INIT_ACTION = "7"


class IsyControllerEvents:
    """Wire pyisyox 6 controller events into HA + dispatch to entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        isy_data: IsyData,
        entry_id: str | None = None,
    ) -> None:
        """Subscribe to event + lifecycle streams from the controller.

        ``entry_id`` is required for the lifecycle Repair flow and for
        reauthentication; when ``None`` the registry still routes events
        but skips both (test fixtures that don't construct a config
        entry rely on this).
        """
        self.isy_data = isy_data
        self.hass = hass
        self.entry_id = entry_id
        self.dev_reg = dr.async_get(hass)
        controller: Controller = isy_data.root

        # Per-(address, control) registry. control == None matches every
        # control for that address (used when an entity wants every
        # update, e.g. binary sensors that re-evaluate on any change).
        self._node_listeners: dict[tuple[str, str | None], list[NodeEventCallback]] = {}
        # All-lifecycle listeners; consumers filter by address inside
        # the callback (cheap — lifecycle events are rare).
        self._lifecycle_listeners: list[LifecycleCallback] = []
        # Per-(var_type, var_id) registry. Variable change frames carry
        # the new value in <eventInfo>, which the dispatcher reads off
        # Event.event_info. When event_info isn't populated (older
        # pyisyox builds) variable dispatch silently no-ops and entities
        # fall back to the optimistic local update from their writes.
        self._variable_listeners: dict[
            tuple[str, str], list[VariableEventCallback]
        ] = {}
        # Per-program-id registry. pyisyox normalises the wire's
        # unpadded id ("8D") to the 4-character form ("008D") before
        # firing the listener, so consumers key on the 4-character id.
        self._program_listeners: dict[str, list[ProgramEventCallback]] = {}
        # WS-status listeners — fan out the {connected: bool} signal
        # entities use for the silver entity-unavailable rule.
        # Per-address: a scene or program was read again and differed.
        self._refreshed_listeners: dict[str, list[Callable[[], None]]] = {}
        self._ws_status_listeners: list[WsStatusCallback] = []
        self._stream_status_listeners: list[StreamStatusCallback] = []
        self._system_update_listeners: list[SystemUpdateCallback] = []
        # The controller replays its past upgrade states, oldest first, on
        # every connect. Only the last one counts, so replayed actions wait
        # in ``_replayed_upgrade_action`` until the stream is live.
        self._upgrade_action: str | None = None
        self._safe_mode: bool | None = None
        self._replayed_upgrade_action: str | None = None
        self._was_live = False
        self._upgrade_timer: Callable[[], None] | None = None
        self._packages_task: asyncio.Task[None] | None = None
        # Seed from the current WS status if the stream is already up
        # by the time we wire in; later status frames correct as needed.
        ws = controller.websocket
        self._ws_connected: bool = ws.connected if ws is not None else True
        # Un-debounced "stream is past the initial status replay" truth,
        # straight from pyisyox EventStreamStatus (CONNECTED only after
        # the post-connect replay drains; SYNCING/INITIALIZING/reconnect
        # => False). Distinct from ``_ws_connected``, which is debounced
        # to stop entities flapping unavailable on brief blips — that
        # debounce holds True across a fast reconnect, so it must NOT
        # gate event emission (the reconnect replay would leak through).
        # The ``event`` platform gates on this instead. Seed semantics:
        # pyisyox ``ws.connected`` is ``status == CONNECTED`` — i.e.
        # already post-replay-drained, not merely TCP-connected — so the
        # initial seed matches ``_ws_connected`` and later ``_on_ws_status``
        # frames keep it correct (CONNECTED→SYNCING is not a valid
        # pyisyox transition, so the seed can't start stale-True).
        self._stream_live: bool = ws.connected if ws is not None else True
        # Pending unavailable-flip timer. Set when the WS goes non-
        # CONNECTED so a brief blip-and-reconnect doesn't bounce every
        # entity through unavailable. Cleared on reconnect (within the
        # debounce window) or when it actually fires.
        self._ws_disconnect_timer: Callable[[], None] | None = None

        self._unsubscribe: list[Callable[[], None]] = [
            controller.add_event_listener(self._on_event),
            controller.add_node_lifecycle_listener(self._on_lifecycle),
            controller.add_program_status_listener(self._on_program_status),
        ]
        # ``Controller.add_status_listener`` errors out if the WS reader
        # isn't running yet. Tests that build a controller without
        # starting the WS (``start_websocket=False``) skip the
        # subscription — entities default to ``_ws_connected=True``
        # there, which matches the test fixture's "everything available"
        # expectation.
        if ws is not None:
            self._unsubscribe.append(controller.add_status_listener(self._on_ws_status))
            # The stream starts during connect(), so it may have given up
            # before this listener existed.
            if ws.status == EventStreamStatus.RECONNECT_FAILED:
                self._start_reauth()

    # --- subscription API for entities -----------------------------------

    @callback
    def subscribe_node(
        self,
        address: str,
        control: str | None,
        listener: NodeEventCallback,
    ) -> Callable[[], None]:
        """Register a callback for events on a single node.

        Args:
            address: Wire address of the node. Required.
            control: Property/control id (e.g. ``"ST"``, ``"OL"``).
                ``None`` matches every control on that address.
            listener: Callback invoked with the raw :class:`Event`.

        Returns:
            An unsubscribe callable. Idempotent.
        """
        key = (address, control)
        listeners = self._node_listeners.setdefault(key, [])
        listeners.append(listener)

        def _unsubscribe() -> None:
            try:
                listeners.remove(listener)
            except ValueError:
                return
            if not listeners:
                # GC empty buckets so the dispatch dict doesn't grow
                # unboundedly across reloads.
                self._node_listeners.pop(key, None)

        return _unsubscribe

    @callback
    def subscribe_lifecycle(self, listener: LifecycleCallback) -> Callable[[], None]:
        """Register a callback for every NodeLifecycleEvent."""
        self._lifecycle_listeners.append(listener)

        def _unsubscribe() -> None:
            try:
                self._lifecycle_listeners.remove(listener)
            except ValueError:
                return

        return _unsubscribe

    @callback
    def subscribe_variable(
        self,
        var_type: int | str,
        var_id: int | str,
        listener: VariableEventCallback,
    ) -> Callable[[], None]:
        """Register a callback for a controller variable's change frames.

        Variable change events flow through the ``_1`` system control
        with action ``"6"`` (current value) or ``"7"`` (init value);
        the ``<var type="..." id="..."><val>`` payload disambiguates
        which variable.

        Args:
            var_type: ``1`` (integer) or ``2`` (state).
            var_id: Numeric variable id.
            listener: Callback invoked with ``(value, init)``. Exactly
                one of the two will be non-``None`` per call.

        Returns:
            An unsubscribe callable.
        """
        key = (str(var_type), str(var_id))
        listeners = self._variable_listeners.setdefault(key, [])
        listeners.append(listener)

        def _unsubscribe() -> None:
            try:
                listeners.remove(listener)
            except ValueError:
                return
            if not listeners:
                self._variable_listeners.pop(key, None)

        return _unsubscribe

    @callback
    def subscribe_program(
        self, program_id: str, listener: ProgramEventCallback
    ) -> Callable[[], None]:
        """Register a callback for one program's status frames.

        pyisyox normalises the wire's unpadded program id (``"8D"``)
        to the 4-character ``/api/programs`` form (``"008D"``) before
        firing the upstream listener, so subscribe with the same
        4-character id you read from ``controller.programs[id]``.

        ``ProgramRecord.status`` / ``running`` are mutated in place
        before this callback fires, so reading
        ``program.status`` from inside the callback returns the new
        value.

        Returns:
            An unsubscribe callable. Idempotent.
        """
        listeners = self._program_listeners.setdefault(program_id, [])
        listeners.append(listener)

        def _unsubscribe() -> None:
            try:
                listeners.remove(listener)
            except ValueError:
                return
            if not listeners:
                self._program_listeners.pop(program_id, None)

        return _unsubscribe

    @callback
    def subscribe_refreshed(
        self, address: str, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a callback for a changed scene or program."""
        listeners = self._refreshed_listeners.setdefault(address, [])
        listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in listeners:
                listeners.remove(listener)

        return _unsubscribe

    @callback
    def notify_refreshed(self, addresses: Iterable[str]) -> None:
        """Update the entities of scenes or programs that were read again."""
        for address in addresses:
            for listener in tuple(self._refreshed_listeners.get(address, ())):
                try:
                    listener()
                except Exception:  # pylint: disable=broad-except
                    _LOGGER.exception("IoX refresh listener for %s raised", address)

    @callback
    def subscribe_ws_status(self, listener: WsStatusCallback) -> Callable[[], None]:
        """Register a callback for WS connected/disconnected flips.

        Fires only on a true edge — repeat status frames carrying the
        same connected value are deduped. Listener is invoked with the
        new ``connected: bool``; entities just call
        :meth:`Entity.async_write_ha_state` so HA re-reads ``available``.
        """
        self._ws_status_listeners.append(listener)

        def _unsubscribe() -> None:
            try:
                self._ws_status_listeners.remove(listener)
            except ValueError:
                return

        return _unsubscribe

    @callback
    def subscribe_stream_status(
        self, listener: StreamStatusCallback
    ) -> Callable[[], None]:
        """Register a callback for every raw stream status change."""
        self._stream_status_listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in self._stream_status_listeners:
                self._stream_status_listeners.remove(listener)

        return _unsubscribe

    @callback
    def subscribe_system_update(
        self, listener: SystemUpdateCallback
    ) -> Callable[[], None]:
        """Register a callback for upgrade state and package list changes."""
        self._system_update_listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in self._system_update_listeners:
                self._system_update_listeners.remove(listener)

        return _unsubscribe

    @property
    def upgrade_action(self) -> str | None:
        """Current :class:`SystemUpgradeAction` code, ``None`` if unknown."""
        return self._upgrade_action

    @property
    def safe_mode(self) -> bool | None:
        """Whether IoX is in safe mode, ``None`` if it didn't say yet."""
        return self._safe_mode

    @property
    def reboot_required(self) -> bool | None:
        """Whether an upgrade needs a reboot, ``None`` before the first connect.

        The controller reports its last upgrade state on connect. Some IoX
        versions send nothing if there is none, which means no reboot either.
        """
        iox = self.isy_data.root.packages.get(IOX_PACKAGE)
        if self._upgrade_action == SystemUpgradeAction.REBOOT_REQUIRED or (
            iox is not None and not iox.is_running
        ):
            return True
        return False if self._was_live else None

    @property
    def stream_status(self) -> EventStreamStatus | None:
        """Raw stream status, or ``None`` without a WebSocket."""
        ws = self.isy_data.root.websocket
        return ws.status if ws is not None else None

    @property
    def ws_connected(self) -> bool:
        """Whether the event stream is currently up. Defaults ``True``
        when there's no WS (test fixtures opt out of the upgrade)."""
        return self._ws_connected

    @property
    def stream_live(self) -> bool:
        """Whether the stream is past the initial status replay (raw
        ``EventStreamStatus.CONNECTED``, un-debounced). The ``event``
        platform gates emission on this so the controller's
        replay-on-connect (every reconnect/restart/reload) doesn't fire
        spurious events. Defaults ``True`` when there's no WS (test
        fixtures opt out of the upgrade)."""
        return self._stream_live

    @callback
    def stop(self) -> None:
        """Drop all controller subscriptions."""
        for unsub in self._unsubscribe:
            unsub()
        self._unsubscribe.clear()
        self._node_listeners.clear()
        self._lifecycle_listeners.clear()
        self._variable_listeners.clear()
        self._program_listeners.clear()
        self._refreshed_listeners.clear()
        self._ws_status_listeners.clear()
        self._stream_status_listeners.clear()
        self._system_update_listeners.clear()
        self._cancel_upgrade_timer()
        if self._packages_task is not None:
            self._packages_task.cancel()
            self._packages_task = None
        if self._ws_disconnect_timer is not None:
            self._ws_disconnect_timer()
            self._ws_disconnect_timer = None

    # --- pyisyox listener entry points -----------------------------------

    @callback
    def _on_event(self, event: Event) -> None:
        """Dispatch a property event to entity listeners.

        Order:
        1. Invoke every listener registered for ``(address, control)``.
        2. Invoke every wildcard listener registered for
           ``(address, None)``.
        """
        if not event.node_address:
            # System events. Variable + program changes ride here on the
            # ``SystemEventControl.TRIGGER`` frame with the payload in
            # event_info. Upgrade states are the other system event this
            # integration acts on. Everything else (heartbeats, config toggles,
            # lifecycle verbs, Z-Wave/Matter status, ...) is logged by
            # pyisyox itself at DEBUG; duplicating it here would just
            # double every line in `verbose:` traces.
            if event.control == SystemEventControl.TRIGGER and event.action in (
                _VAR_VALUE_ACTION,
                _VAR_INIT_ACTION,
            ):
                self._dispatch_variable_event(event)
            elif event.control == SystemEventControl.SYSTEM_UPGRADE:
                self._on_system_upgrade(event.action)
            elif event.control == SystemEventControl.SYSTEM_STATUS:
                self._on_system_status(event.action)
            return

        address = event.node_address

        # Per-control listeners
        for listener in tuple(self._node_listeners.get((address, event.control), ())):
            try:
                listener(event)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception(
                    "IoX listener for %s/%s raised", address, event.control
                )
        # Wildcard ("any control") listeners
        for listener in tuple(self._node_listeners.get((address, None), ())):
            try:
                listener(event)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("IoX wildcard listener for %s raised", address)

    @callback
    def _dispatch_variable_event(self, event: Event) -> None:
        """Parse the ``<var type id><val>/<init>`` payload and fan out."""
        event_info = getattr(event, "event_info", "") or ""
        if not event_info:
            return

        try:
            # event_info is the inner XML (no <eventInfo> wrapper) — wrap
            # it so ElementTree has a single root element to parse.
            root = ET.fromstring(f"<wrap>{event_info}</wrap>")  # noqa: S314
        except ET.ParseError:
            _LOGGER.debug(
                "IoX variable event_info unparsable; dropping (control=%s action=%s)",
                event.control,
                event.action,
            )
            return

        var_el = root.find("var")
        if var_el is None:
            return
        var_type = var_el.get("type", "")
        var_id = var_el.get("id", "")
        if not var_type or not var_id:
            return

        value: int | None = None
        init: int | None = None
        if event.action == _VAR_VALUE_ACTION:
            value_el = var_el.find("val")
            if value_el is not None and value_el.text:
                try:
                    value = int(value_el.text)
                except ValueError:
                    return
        else:  # init action
            init_el = var_el.find("init")
            if init_el is not None and init_el.text:
                try:
                    init = int(init_el.text)
                except ValueError:
                    return
        if value is None and init is None:
            return

        for listener in tuple(self._variable_listeners.get((var_type, var_id), ())):
            try:
                listener(value, init)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception(
                    "IoX variable listener for %s/%s raised", var_type, var_id
                )

    @callback
    def _on_lifecycle(self, event: NodeLifecycleEvent) -> None:
        """Dispatch a node-lifecycle event to all subscribers.

        pyisyox already logs the raw lifecycle frame at DEBUG
        (``System event: node_lifecycle = …``); here we only act on it.
        ``NodeLifecycleAction.label`` lower-cases the member name (or
        echoes the raw value for codes pyisyox doesn't know); we
        title-case it for the Repair card.
        """
        verb = NodeLifecycleAction.label(event.raw_action)

        # The reload-required verbs invalidate the cached node registry
        # (added/removed/renamed/enabled/revised). HA has no live-merge path
        # for those, so surface a Repair card that lets the user trigger a
        # reload at a safe moment. PartialRefresh handles changed scenes.
        if event.requires_reload and not event.changes_scene:
            self.raise_reload_repair(
                verb.replace("_", " ").title(), event.node_address or "(controller)"
            )

        for listener in tuple(self._lifecycle_listeners):
            try:
                listener(event)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("IoX lifecycle listener raised")

    @callback
    def _on_program_status(self, event: ProgramStatusEvent) -> None:
        """Dispatch a program-status update to entities subscribed to that id.

        pyisyox already mutated ``ProgramRecord.status`` /
        ``running`` before firing this; entities just need to refresh
        their HA state.
        """
        listeners = self._program_listeners.get(event.address, ())
        for listener in tuple(listeners):
            try:
                listener(event)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("IoX program listener for %s raised", event.address)

    @callback
    def _on_ws_status(self, status: EventStreamStatus) -> None:
        """Boil ``EventStreamStatus`` down to ``connected: bool``.

        Non-CONNECTED transitions are debounced by
        :data:`WS_UNAVAILABLE_DEBOUNCE_SECONDS` (eisy blips and
        reconnects within seconds). Reconnect reported instantly;
        WARN on the unavailable flip, INFO on reconnect.

        ``RECONNECT_FAILED`` means the controller rejected the login and
        pyisyox stopped trying, so ask the user for new credentials.
        """
        for listener in tuple(self._stream_status_listeners):
            try:
                listener()
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("IoX stream-status listener raised")

        if status == EventStreamStatus.RECONNECT_FAILED:
            self._start_reauth()

        actually_connected = status == EventStreamStatus.CONNECTED
        # Track the live/replay state immediately (no debounce) so the
        # event platform never emits the post-connect status replay,
        # incl. on a fast reconnect where ``_ws_connected`` stays True.
        self._stream_live = actually_connected
        self._track_upgrade_replay(actually_connected)

        if actually_connected:
            # Reconnect: cancel any pending unavailable flip; if
            # entities were already flipped to unavailable, flip them
            # back now.
            if self._ws_disconnect_timer is not None:
                self._ws_disconnect_timer()
                self._ws_disconnect_timer = None
            if self._ws_connected:
                return
            self._ws_connected = True
            _LOGGER.info(
                "IoX event stream reconnected (%s)",
                self.isy_data.root.config.uuid,
            )
            self._fan_out_ws_status(True)
            return

        # Non-CONNECTED frame. We're already disconnected: nothing
        # changes for entities. (The status enum may flip among the
        # various non-CONNECTED values during a slow reconnect; we
        # don't act on those.)
        if not self._ws_connected:
            return
        # Already scheduled a flip; don't reschedule.
        if self._ws_disconnect_timer is not None:
            return
        self._ws_disconnect_timer = async_call_later(
            self.hass,
            WS_UNAVAILABLE_DEBOUNCE_SECONDS,
            self._fire_ws_unavailable,
        )
        _LOGGER.debug(
            "IoX event stream non-CONNECTED (status=%s); marking "
            "entities unavailable in %ds unless it recovers",
            status.value,
            WS_UNAVAILABLE_DEBOUNCE_SECONDS,
        )

    @callback
    def _track_upgrade_replay(self, connected: bool) -> None:
        """Apply the last replayed upgrade state once the stream is live."""
        if not connected:
            if self.stream_status == EventStreamStatus.INITIALIZING:
                self._replayed_upgrade_action = None
                self._safe_mode = None
            return
        was_live, self._was_live = self._was_live, True
        self._set_upgrade_action(self._replayed_upgrade_action)
        # The package list was loaded during setup. After a reconnect the
        # controller may have been upgraded or rebooted.
        if was_live or not self.isy_data.root.packages:
            self._refresh_packages()

    @callback
    def _on_system_status(self, action: str) -> None:
        """Handle a system status; busy and idle alternate all the time."""
        safe_mode = action == SystemStatus.SAFE_MODE
        if safe_mode != self._safe_mode:
            self._safe_mode = safe_mode
            self._fan_out_system_update()

    @callback
    def _on_system_upgrade(self, action: str) -> None:
        """Handle an upgrade state from the controller."""
        self._replayed_upgrade_action = action
        if not self._stream_live:
            return
        self._set_upgrade_action(action)
        # Also while upgrading: the controller looks for new versions first,
        # and installs the packages one by one.
        self._refresh_packages()

    @callback
    def upgrade_requested(self) -> None:
        """Show an upgrade as in progress until the controller reports it."""
        self._set_upgrade_action(SystemUpgradeAction.ACTIVE, UPGRADE_START_TIMEOUT)

    @callback
    def _set_upgrade_action(
        self, action: str | None, timeout: int = UPGRADE_FINISH_TIMEOUT
    ) -> None:
        self._upgrade_action = action
        self._cancel_upgrade_timer()
        if action == SystemUpgradeAction.ACTIVE:
            self._upgrade_timer = async_call_later(
                self.hass, timeout, self._on_upgrade_timeout
            )
        self._fan_out_system_update()

    @callback
    def _cancel_upgrade_timer(self) -> None:
        if self._upgrade_timer is not None:
            self._upgrade_timer()
            self._upgrade_timer = None

    @callback
    def _on_upgrade_timeout(self, _now: object) -> None:
        """Stop showing an upgrade the controller went quiet about."""
        self._upgrade_timer = None
        self._upgrade_action = None
        _LOGGER.warning(
            "The eisy hasn't reported the result of its upgrade; check it in eisy-ui"
        )
        self._fan_out_system_update()
        self._refresh_packages()

    @callback
    def _refresh_packages(self) -> None:
        """Read the package list again in the background."""
        if self._packages_task is not None:
            self._packages_task.cancel()
        self._packages_task = self.hass.async_create_background_task(
            self._async_refresh_packages(), "udi_iox refresh packages"
        )

    async def _async_refresh_packages(self) -> None:
        controller = self.isy_data.root
        for delay in PACKAGES_REFRESH_DELAYS:
            await asyncio.sleep(delay)
            try:
                await controller.refresh_packages()
            except (
                AiohttpClientError,
                AuthError,
                ClientError,
                ControllerNotConnectedError,
                TimeoutError,
            ) as err:
                _LOGGER.debug("Unable to read the IoX package list: %s", err)
                continue
            self._update_device_version()
            self._fan_out_system_update()
            return

    @callback
    def _update_device_version(self) -> None:
        """Show the IoX version on the eisy device after an upgrade."""
        version = self.isy_data.root.firmware_version
        if self.entry_id is None or version is None:
            return
        device = self.dev_reg.async_get_device_by_identifier(
            (DOMAIN, self.isy_data.uuid), self.entry_id
        )
        if device is not None and device.sw_version != version:
            self.dev_reg.async_update_device(device.id, sw_version=version)

    @callback
    def _fan_out_system_update(self) -> None:
        """Invoke every system update listener."""
        for listener in tuple(self._system_update_listeners):
            try:
                listener()
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("IoX system-update listener raised")

    @callback
    def _start_reauth(self) -> None:
        """Start the reauthentication flow for this config entry."""
        if self.entry_id is None:
            return
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        if entry is not None:
            entry.async_start_reauth(self.hass)

    @callback
    def _fire_ws_unavailable(self, _now: object) -> None:
        """Debounce timer fired without a reconnect — flip unavailable."""
        self._ws_disconnect_timer = None
        self._ws_connected = False
        _LOGGER.info(
            "IoX event stream did not reconnect within %ds — entities "
            "for controller %s now report unavailable",
            WS_UNAVAILABLE_DEBOUNCE_SECONDS,
            self.isy_data.root.config.uuid,
        )
        self._fan_out_ws_status(False)

    @callback
    def _fan_out_ws_status(self, connected: bool) -> None:
        """Invoke every subscribed WS-status listener."""
        for listener in tuple(self._ws_status_listeners):
            try:
                listener(connected)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("IoX ws-status listener raised")

    @callback
    def raise_reload_repair(
        self, verb: str = "", address: str = "", *, programs: bool = False
    ) -> None:
        """Create or update the Repair issue that asks for a reload.

        There is one per entry: a later change replaces the text of the
        first. It stays until the user submits the fix flow, which reloads
        the entry.
        """
        if self.entry_id is None:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{ISSUE_LIFECYCLE_RELOAD}.{self.entry_id}",
            data={"entry_id": self.entry_id},
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PROGRAMS_RELOAD
            if programs
            else ISSUE_LIFECYCLE_RELOAD,
            translation_placeholders=(
                None if programs else {"verb": verb, "address": address}
            ),
        )
