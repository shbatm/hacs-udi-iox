"""Changed scenes and programs are read again without a reload."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pyisyox.client import ClientError, LoadResult, NodeTree
from pyisyox.testing import make_program_record
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.udi_iox import partial_refresh
from custom_components.udi_iox.const import DOMAIN

SCENE = "55090"
LIGHT = "AA AA AA 1"
OUTLET = "BB BB BB 1"
PROGRAM = "0010"
KEYS = iter(range(1, 1000))


@pytest.fixture
def platforms() -> list[Platform]:
    return [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.LIGHT, Platform.SWITCH]


@pytest.fixture
def reads() -> list[str]:
    """What was read from the controller."""
    return []


@pytest.fixture
def eisy(
    populated_controller, reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> LoadResult:
    """The state on the controller, for tests to change."""
    state = deepcopy(populated_controller._loaded)

    async def _node_tree(_profile: object) -> NodeTree:
        reads.append("nodes")
        fresh = deepcopy(state)
        return NodeTree(fresh.nodes, fresh.groups, fresh.folders)

    async def _programs() -> tuple[dict, list]:
        reads.append("programs")
        return deepcopy(state.programs), []

    monkeypatch.setattr(partial_refresh, "ATTEMPT_DELAYS", (0, 0))
    monkeypatch.setattr(populated_controller._client, "get_node_tree", _node_tree)
    monkeypatch.setattr(populated_controller._client, "get_programs", _programs)
    return state


@pytest.fixture
def lifecycle(populated_controller) -> Callable[[str], None]:
    def _send(action: str) -> None:
        populated_controller.feed_event_frame(
            f'<Event seqnum="1"><control>_3</control><action>{action}</action>'
            f"<node>{LIGHT}</node><eventInfo></eventInfo></Event>"
        )

    return _send


@pytest.fixture
def programs_changed(populated_controller) -> Callable[[], None]:
    def _send() -> None:
        populated_controller.feed_event_frame(
            '<Event seqnum="1"><control>_1</control><action>2</action>'
            f"<node></node><eventInfo>key.{next(KEYS)}</eventInfo></Event>"
        )

    _send()  # The controller sends the current key on connect.
    return _send


async def _settle(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=partial_refresh.SETTLE_SECONDS + 1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)


def _issue(hass: HomeAssistant, entry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"lifecycle_reload_required.{entry.entry_id}"
    )


def _entity_id(hass: HomeAssistant, platform: Platform, suffix: str) -> str:
    registry = er.async_get(hass)
    matches = [
        entry.entity_id
        for entry in registry.entities.values()
        if entry.domain == platform and entry.unique_id.endswith(f"_{suffix}")
    ]
    assert len(matches) == 1, matches
    return matches[0]


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_new_scene_member_counts(
    hass: HomeAssistant, eisy, reads, init_integration, lifecycle, populated_controller
) -> None:
    """The scene follows a member that was added after setup."""
    scene = _entity_id(hass, Platform.SWITCH, SCENE)
    button = _entity_id(hass, Platform.SWITCH, OUTLET)
    assert hass.states.get(scene).state == "off"
    assert hass.states.get(scene).attributes["group_entities"] == [button]

    # KeypadButton isn't dimmable, so the scene stays a switch.
    eisy.groups[SCENE].member_addresses = (OUTLET, "AA AA AA 2")
    for action in ("MV", "LU", "MV"):
        lifecycle(action)
    assert reads == []
    await _settle(hass)

    assert reads == ["nodes"]
    populated_controller.feed_event_frame(
        '<Event seqnum="2"><control>ST</control><action uom="100">255</action>'
        "<node>AA AA AA 2</node></Event>"
    )
    await hass.async_block_till_done()
    assert hass.states.get(scene).state == "on"
    assert _issue(hass, init_integration) is None


async def test_removed_scene_member(
    hass: HomeAssistant, eisy, init_integration, lifecycle
) -> None:
    scene = _entity_id(hass, Platform.SWITCH, SCENE)
    eisy.groups[SCENE].member_addresses = ()
    lifecycle("RG")
    await _settle(hass)
    assert hass.states.get(scene).attributes["group_entities"] == []
    assert _issue(hass, init_integration) is None


async def test_scene_that_becomes_a_light_needs_a_reload(
    hass: HomeAssistant, eisy, init_integration, lifecycle
) -> None:
    eisy.groups[SCENE].member_addresses = (OUTLET, LIGHT)
    lifecycle("MV")
    await _settle(hass)
    issue = _issue(hass, init_integration)
    assert issue is not None
    assert issue.translation_placeholders == {
        "verb": "Scene type changed",
        "address": "Living Room Scene",
    }


async def test_edited_program_updates_its_entities(
    hass: HomeAssistant, eisy, reads, init_integration, programs_changed
) -> None:
    status = _entity_id(hass, Platform.BINARY_SENSOR, f"{PROGRAM}_status")
    run = _entity_id(hass, Platform.BUTTON, f"{PROGRAM}_run")
    movie = _entity_id(hass, Platform.SWITCH, "0001")
    assert hass.states.get(status).state == "on"

    eisy.programs[PROGRAM].loaded = False
    eisy.programs[PROGRAM].status = False
    eisy.programs["0002"].loaded = False  # the actions program
    programs_changed()
    programs_changed()
    await _settle(hass)
    assert reads == ["programs"]
    for entity_id in (status, run, movie):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    eisy.programs[PROGRAM].loaded = eisy.programs["0002"].loaded = True
    programs_changed()
    await _settle(hass)
    assert hass.states.get(status).state == "off"
    assert hass.states.get(run).state != STATE_UNAVAILABLE
    assert hass.states.get(movie).state == "off"
    assert _issue(hass, init_integration) is None


@pytest.mark.parametrize("change", ["added", "removed", "renamed", "unpaired"])
async def test_new_program_entities_need_a_reload(
    hass: HomeAssistant, eisy, init_integration, programs_changed, change: str
) -> None:
    if change == "added":
        eisy.programs["0099"] = make_program_record("0099", "New", path="Folder/New")
    elif change == "removed":
        del eisy.programs[PROGRAM]
    elif change == "renamed":
        eisy.programs[PROGRAM].name = "Sunrise Lights"
    else:
        del eisy.programs["0002"]
    programs_changed()
    await _settle(hass)
    issue = _issue(hass, init_integration)
    assert issue is not None
    assert issue.translation_key == "programs_reload_required"


async def test_ignored_and_moved_programs_need_nothing(
    hass: HomeAssistant, eisy, init_integration, programs_changed
) -> None:
    eisy.programs["0099"] = make_program_record(
        "0099", "New {IGNORE ME}", path="Folder/New {IGNORE ME}"
    )
    eisy.programs[PROGRAM].path = "Elsewhere/Sunset Lights"
    programs_changed()
    await _settle(hass)
    assert _issue(hass, init_integration) is None


@pytest.mark.parametrize(
    ("read", "key"),
    [
        ("get_node_tree", "lifecycle_reload_required"),
        ("get_programs", "programs_reload_required"),
    ],
)
async def test_failing_read_asks_for_a_reload(
    hass: HomeAssistant,
    eisy,
    init_integration,
    lifecycle,
    programs_changed,
    populated_controller,
    monkeypatch: pytest.MonkeyPatch,
    read: str,
    key: str,
) -> None:
    attempts = []

    async def _fail(*_args: object) -> None:
        attempts.append(read)
        raise ClientError("busy")

    monkeypatch.setattr(populated_controller._client, read, _fail)
    if read == "get_programs":
        programs_changed()
    else:
        lifecycle("MV")
    await _settle(hass)
    assert len(attempts) == 2
    issue = _issue(hass, init_integration)
    assert issue is not None
    assert issue.translation_key == key


async def test_change_during_a_refresh_is_not_lost(
    hass: HomeAssistant,
    eisy,
    init_integration,
    lifecycle,
    populated_controller,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = 0
    get_node_tree = populated_controller._client.get_node_tree

    async def _slow(profile: object) -> NodeTree:
        nonlocal answers
        answers += 1
        tree = await get_node_tree(profile)
        if answers == 1:
            eisy.groups[SCENE].member_addresses = ()
            lifecycle("RG")
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        return tree

    monkeypatch.setattr(populated_controller._client, "get_node_tree", _slow)
    lifecycle("MV")
    await _settle(hass)
    assert answers == 2
    assert populated_controller.groups[SCENE].member_addresses == ()


async def test_unload_cancels_a_waiting_refresh(
    hass: HomeAssistant, eisy, reads, init_integration, lifecycle
) -> None:
    lifecycle("MV")
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await _settle(hass)
    assert reads == []


def _not_loaded(hass: HomeAssistant, entry) -> str | None:
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"programs_not_loaded.{entry.entry_id}"
    )
    return issue and issue.translation_placeholders["programs"]


async def test_issue_lists_programs_that_did_not_load(
    hass: HomeAssistant, eisy, init_integration, programs_changed, populated_controller
) -> None:
    assert _not_loaded(hass, init_integration) is None

    eisy.programs[PROGRAM].loaded = eisy.programs["0002"].loaded = False
    programs_changed()
    await _settle(hass)
    assert _not_loaded(hass, init_integration) == (
        "- HA.switch/Movie Mode/actions (0002)\n- Lighting/Sunset Lights (0010)"
    )

    # An event can repair one, without a new read.
    populated_controller.feed_event_frame(
        '<Event seqnum="2"><control>_1</control><action>0</action><node></node>'
        "<eventInfo><id>2</id><s>21</s></eventInfo></Event>"
    )
    assert _not_loaded(hass, init_integration) == "- Lighting/Sunset Lights (0010)"

    eisy.programs["0002"].loaded = True

    # Nothing to correct once it is deleted.
    del eisy.programs[PROGRAM]
    programs_changed()
    await _settle(hass)
    assert _not_loaded(hass, init_integration) is None


@pytest.mark.parametrize("enabled", [True, False])
async def test_issue_at_setup_and_unload(
    hass: HomeAssistant,
    populated_controller,
    mock_config_entry,
    enabled: bool,
) -> None:
    populated_controller._loaded.programs[PROGRAM].loaded = False
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={"enable_programs": enabled}
    )
    with (
        patch(
            "custom_components.udi_iox.Controller", return_value=populated_controller
        ),
        patch("pyisyox.Controller.connect", new=AsyncMock()),
        patch("pyisyox.Controller.stop", new=AsyncMock()),
        patch("custom_components.udi_iox.PLATFORMS", []),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        assert (_not_loaded(hass, mock_config_entry) is not None) is enabled
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert _not_loaded(hass, mock_config_entry) is None
