"""Tests for the udi_iox config flow.

Pins the auth-error → ConfigEntryAuthFailed mapping, the
connection-error → ConfigEntryNotReady mapping, and that the flow wires
up ``PortalAuth``. The classifier and entity wiring don't run —
validate_input opens a short-lived controller, reads ``config.uuid``,
and tears down.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from homeassistant import config_entries, data_entry_flow
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.helpers.selector import TextSelector, TextSelectorType
from homeassistant.helpers.service_info import ssdp
from pyisyox import AuthError, ClientError, Controller, HTTPError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.udi_iox.config_flow import UDN_UUID_PREFIX
from custom_components.udi_iox.const import DOMAIN


async def _start_user_flow(hass) -> dict:
    """Kick off the user step and return the form result."""
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


def _build_user_input(**overrides) -> dict:
    """Default valid user input; tests override fields they care about."""
    base = {
        CONF_HOST: "https://eisy.local:443",
        CONF_USERNAME: "admin@example.com",
        CONF_PASSWORD: "swordfish",
        CONF_VERIFY_SSL: False,
    }
    base.update(overrides)
    return base


def _patch_validate(uuid: str = "test-uuid", **kwargs):
    """Patch validate_input — most tests want to bypass the network."""
    return patch(
        "custom_components.udi_iox.config_flow.validate_input",
        AsyncMock(return_value={"title": "test (portal)", "uuid": uuid}, **kwargs),
    )


OPTIONS = {
    "ignore_string": "{IGNORE ME}",
    "sensor_string": "sensor",
    "restore_light_state": False,
    "enable_variables": True,
    "enable_programs": True,
    "enable_networking": False,
}


def _patch_setup():
    return patch(
        "custom_components.udi_iox.async_setup_entry", AsyncMock(return_value=True)
    )


async def _finish_user_flow(hass, flow_id: str) -> None:
    """The user fixes the problem and still gets an entry."""
    configure = hass.config_entries.flow.async_configure
    with _patch_validate("fixed-uuid"), _patch_setup():
        result = await configure(flow_id, _build_user_input())
        assert result["step_id"] == "options"
        result = await configure(flow_id, OPTIONS)
        await hass.async_block_till_done()
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "fixed-uuid"


async def _finish_entry_flow(hass, flow_id: str, user_input: dict, reason: str) -> None:
    """The user fixes the problem and reauth or reconfigure succeeds."""
    with _patch_validate("reauth-uuid"), _patch_setup():
        result = await hass.config_entries.flow.async_configure(flow_id, user_input)
        await hass.async_block_till_done()
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == reason


# --- happy paths ------------------------------------------------------


async def test_user_step_form_renders(hass) -> None:
    """Initial user step shows the form with defaults."""
    result = await _start_user_flow(hass)
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}


def _assert_password_selector(result: dict) -> None:
    """The password field is declared as a password."""
    field = result["data_schema"].schema[CONF_PASSWORD]
    assert isinstance(field, TextSelector)
    assert field.config["type"] == TextSelectorType.PASSWORD


async def test_password_fields_use_password_selector(hass) -> None:
    _assert_password_selector(await _start_user_flow(hass))
    entry = _add_entry(hass)
    _assert_password_selector(await entry.start_reauth_flow(hass))
    _assert_password_selector(await entry.start_reconfigure_flow(hass))


async def test_user_step_advances_to_options_step(hass) -> None:
    """Valid credentials no longer CREATE_ENTRY directly — the flow
    advances to the options step so the user can confirm or tune
    integration toggles (variables / programs / network / sensor
    strings) before any entities are created."""
    flow = await _start_user_flow(hass)
    with _patch_validate("portal-uuid"):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "options"
    # Defaults are visible on the schema so the user can one-click submit.
    schema = result["data_schema"]
    defaults = {field.schema: field.default() for field in schema.schema}
    assert defaults["enable_variables"] is True
    assert defaults["enable_programs"] is False
    assert defaults["enable_networking"] is False
    assert defaults["restore_light_state"] is False
    assert defaults["sensor_string"] == "{SENSOR}"
    assert defaults["ignore_string"] == "{IGNORE ME}"


async def test_options_step_creates_entry_with_data_and_options(hass) -> None:
    """Submitting the options step lands ``CREATE_ENTRY`` with both
    credentials in ``data`` and the user's toggles in ``options``, so
    setup respects the choices immediately rather than waiting for a
    post-install options-flow visit."""
    flow = await _start_user_flow(hass)
    with (
        _patch_validate("portal-uuid"),
        patch(
            "custom_components.udi_iox.async_setup_entry",
            AsyncMock(return_value=True),
        ),
    ):
        # Step 1 — credentials → options step.
        await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
        # Step 2 — options (mix of defaults and a non-default toggle).
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                "ignore_string": "{IGNORE ME}",
                "sensor_string": "sensor",
                "restore_light_state": False,
                "enable_variables": True,
                "enable_programs": False,
                "enable_networking": True,
            },
        )
        await hass.async_block_till_done()
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "portal-uuid"
    assert result["data"][CONF_USERNAME] == "admin@example.com"
    assert result["options"]["enable_programs"] is False
    assert result["options"]["enable_networking"] is True


async def test_options_step_round_trips_non_default_toggles(hass) -> None:
    """Non-default toggles flipped in the options step land verbatim on
    the entry — guards against the helper silently re-applying defaults
    over user input."""
    flow = await _start_user_flow(hass)
    with (
        _patch_validate("rtrip-uuid"),
        patch(
            "custom_components.udi_iox.async_setup_entry",
            AsyncMock(return_value=True),
        ),
    ):
        await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                "ignore_string": "{HIDE}",
                "sensor_string": "binary",
                "restore_light_state": True,  # flipped from default
                "enable_variables": False,  # flipped from default
                "enable_programs": True,  # flipped from default
                "enable_networking": True,  # flipped from default
            },
        )
        await hass.async_block_till_done()
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    opts = result["options"]
    assert opts["restore_light_state"] is True
    assert opts["enable_variables"] is False
    assert opts["enable_programs"] is True
    assert opts["enable_networking"] is True
    assert opts["ignore_string"] == "{HIDE}"
    assert opts["sensor_string"] == "binary"


async def test_options_step_without_credentials_bounces_to_user(hass) -> None:
    """Defensive — if the options step somehow runs without
    ``self._user_input`` populated (deep-link, flow-manager re-entry
    after a restart, race between duplicate ``async_configure`` calls),
    bounce back to the user step instead of asserting / 500-ing the
    flow."""
    from custom_components.udi_iox.config_flow import ConfigFlow

    flow = ConfigFlow()
    flow.hass = hass
    # Skip the user step entirely — invoke options directly.
    result = await flow.async_step_options()
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_ssdp_discovery_walks_both_steps_to_create_entry(hass) -> None:
    """End-to-end discovery path: SSDP → user step (host prefilled by
    discovery) → options step → CREATE_ENTRY. The two-step refactor
    must not break the discovered-host flow."""
    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=_ssdp_info(host="9.9.9.9"),
    )
    assert flow["step_id"] == "user"
    with (
        _patch_validate("ssdp-uuid"),
        patch(
            "custom_components.udi_iox.async_setup_entry",
            AsyncMock(return_value=True),
        ),
    ):
        options_form = await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
        assert options_form["step_id"] == "options"
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                "ignore_string": "{IGNORE ME}",
                "sensor_string": "sensor",
                "restore_light_state": False,
                "enable_variables": True,
                "enable_programs": True,
                "enable_networking": False,
            },
        )
        await hass.async_block_till_done()
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "ssdp-uuid"
    assert result["data"][CONF_USERNAME] == "admin@example.com"


async def test_unique_id_prevents_duplicate_entries(hass) -> None:
    """A second flow with the same controller uuid aborts as
    already_configured — the abort fires at the user step (before
    advancing to the new options step), so a duplicate never wastes
    the user's time tuning toggles for an entry that won't be created."""
    setup_patch = patch(
        "custom_components.udi_iox.async_setup_entry",
        AsyncMock(return_value=True),
    )
    options_input = {
        "ignore_string": "{IGNORE ME}",
        "sensor_string": "sensor",
        "restore_light_state": False,
        "enable_variables": True,
        "enable_programs": True,
        "enable_networking": False,
    }
    # First entry: walk through both steps so CREATE_ENTRY fires.
    flow1 = await _start_user_flow(hass)
    with _patch_validate("dup-uuid"), setup_patch:
        await hass.config_entries.flow.async_configure(
            flow1["flow_id"], _build_user_input()
        )
        await hass.config_entries.flow.async_configure(flow1["flow_id"], options_input)
        await hass.async_block_till_done()
    # Second flow with the same uuid → abort at the user step.
    flow2 = await _start_user_flow(hass)
    with _patch_validate("dup-uuid"), setup_patch:
        result = await hass.config_entries.flow.async_configure(
            flow2["flow_id"], _build_user_input()
        )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# --- error paths ------------------------------------------------------


async def test_invalid_auth_surfaces_error_on_password(hass) -> None:
    from custom_components.udi_iox.config_flow import InvalidAuth

    flow = await _start_user_flow(hass)
    with patch(
        "custom_components.udi_iox.config_flow.validate_input",
        AsyncMock(side_effect=InvalidAuth),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["errors"] == {CONF_PASSWORD: "invalid_auth"}
    await _finish_user_flow(hass, flow["flow_id"])


async def test_cannot_connect_surfaces_base_error(hass) -> None:
    from custom_components.udi_iox.config_flow import CannotConnect

    flow = await _start_user_flow(hass)
    with patch(
        "custom_components.udi_iox.config_flow.validate_input",
        AsyncMock(side_effect=CannotConnect),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
    assert result["errors"] == {"base": "cannot_connect"}
    await _finish_user_flow(hass, flow["flow_id"])


async def test_invalid_host_surfaces_base_error(hass) -> None:
    from custom_components.udi_iox.config_flow import InvalidHost

    flow = await _start_user_flow(hass)
    with patch(
        "custom_components.udi_iox.config_flow.validate_input",
        AsyncMock(side_effect=InvalidHost),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
    assert result["errors"] == {"base": "invalid_host"}
    await _finish_user_flow(hass, flow["flow_id"])


async def test_unknown_exception_surfaces_unknown_error(hass) -> None:
    """Defensive — any unexpected error in validate_input becomes an
    ``unknown`` form error rather than a 500."""
    flow = await _start_user_flow(hass)
    with patch(
        "custom_components.udi_iox.config_flow.validate_input",
        AsyncMock(side_effect=RuntimeError("synthetic")),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
    assert result["errors"] == {"base": "unknown"}
    await _finish_user_flow(hass, flow["flow_id"])


# --- validate_input ---------------------------------------------------


async def test_validate_input_uses_portal_auth(hass) -> None:
    """``validate_input`` wires the controller up with ``PortalAuth``."""
    from custom_components.udi_iox.config_flow import validate_input

    captured: dict = {}

    class FakeController:
        def __init__(self, *args, auth=None, **kwargs):
            captured["auth"] = auth
            self.config = type("C", (), {"uuid": "u"})()
            #: Mirrors :attr:`pyisyox.Controller.name` — the
            #: user-assigned root-group label. ``validate_input``
            #: reads it for the config-entry title.
            self.name = ""

        async def connect(self, *, start_websocket=True):
            pass

        async def stop(self):
            pass

    with patch("custom_components.udi_iox.config_flow.Controller", FakeController):
        await validate_input(hass, _build_user_input())

    from pyisyox import PortalAuth

    assert isinstance(captured["auth"], PortalAuth)


#: What ``Controller.connect`` really raises, and the form error for each.
CONNECT_ERRORS = [
    (AuthError("login failed: HTTP 401"), {CONF_PASSWORD: "invalid_auth"}),
    (HTTPError(503, "https://eisy.local/api/config"), {"base": "cannot_connect"}),
    (ClientError("invalid JSON"), {"base": "cannot_connect"}),
    (aiohttp.ClientConnectionError("down"), {"base": "cannot_connect"}),
    (TimeoutError(), {"base": "cannot_connect"}),
]


@pytest.mark.parametrize(("raised", "errors"), CONNECT_ERRORS)
async def test_user_step_translates_connect_errors(
    hass, raised: Exception, errors: dict[str, str]
) -> None:
    """Each connect error shows its form error and closes the controller."""
    flow = await _start_user_flow(hass)
    with (
        patch.object(Controller, "connect", AsyncMock(side_effect=raised)),
        patch.object(Controller, "stop", AsyncMock()) as stop,
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], _build_user_input()
        )
    assert result["step_id"] == "user"
    assert result["errors"] == errors
    stop.assert_awaited_once()
    await _finish_user_flow(hass, flow["flow_id"])


async def test_ssdp_aborts_when_existing_entry_is_ignored(hass) -> None:
    """An SSDP rediscovery of an ignored entry aborts with
    ``already_configured`` rather than updating the host."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aabbccddeeff",
        source=config_entries.SOURCE_IGNORE,
        data={CONF_HOST: "http://1.2.3.4:8080"},
    )
    entry.add_to_hass(hass)

    info = _ssdp_info(host="5.6.7.8")
    info.upnp[ssdp.ATTR_UPNP_UDN] = f"{UDN_UUID_PREFIX}aabbccddeeff"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=info
    )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    # Host stays untouched.
    assert entry.data[CONF_HOST] == "http://1.2.3.4:8080"


async def test_dhcp_rediscovery_preserves_existing_port(hass) -> None:
    """A DHCP rediscovery (which passes ``port=None``) keeps the
     entry's existing port via the ``elif parsed_url.port`` branch
    ."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:01",
        data={CONF_HOST: "http://1.2.3.4:9090"},
    )
    entry.add_to_hass(hass)

    info = _dhcp_info(host="5.6.7.8")
    info.macaddress = "aabbccddee01"
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=info
    )
    await hass.async_block_till_done()
    assert entry.data[CONF_HOST] == "http://5.6.7.8:9090"


async def test_ssdp_discovery_prefills_the_api_address(hass) -> None:
    """The eisy announces http on port 8080, but its API is https on 443."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=_ssdp_info(host="9.9.9.9"),
    )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    host = next(k for k in result["data_schema"].schema if k == CONF_HOST)
    assert host.default() == "https://9.9.9.9:443"


async def test_validate_input_rejects_non_http_scheme(hass) -> None:
    """A host without http:// or https:// is treated as an InvalidHost."""
    from custom_components.udi_iox.config_flow import InvalidHost, validate_input

    with pytest.raises(InvalidHost):
        await validate_input(hass, _build_user_input(**{CONF_HOST: "eisy.local:443"}))


@pytest.mark.parametrize(
    ("controller_name", "expected_title"),
    [
        ("Skynet ISY", "Skynet ISY (eisy.local)"),  # named hub → "<name> (<host>)"
        ("", "eisy.local"),  # unnamed → host alone
    ],
)
async def test_validate_input_title_includes_host(
    hass, controller_name, expected_title
) -> None:
    """The integration card title carries the host so a changed IP /
    hostname is visible without opening the entry."""
    from custom_components.udi_iox.config_flow import validate_input

    class FakeController:
        def __init__(self, *args, **kwargs):
            self.config = type("C", (), {"uuid": "u"})()
            self.name = controller_name

        async def connect(self, *, start_websocket=True):
            pass

        async def stop(self):
            pass

    with patch("custom_components.udi_iox.config_flow.Controller", FakeController):
        info = await validate_input(hass, _build_user_input())

    assert info["title"] == expected_title


# --- discovery (SSDP / DHCP) ------------------------------------------

_UUID = "00:21:b9:01:23:45"

# pytest-homeassistant-custom-component stubs SsdpServiceInfo /
# DhcpServiceInfo to argument-less classes, so we duck-type the discovery
# payloads (the flow manager just forwards ``data`` to the step handler).


def _ssdp_info(model_version: str = "6.0.4", host: str = "1.2.3.4") -> SimpleNamespace:
    return SimpleNamespace(
        ssdp_location=f"http://{host}:8080/desc",
        upnp={
            ssdp.ATTR_UPNP_FRIENDLY_NAME: "eisy Controller",
            ssdp.ATTR_UPNP_UDN: f"uuid:{_UUID}",
            "modelVersion": model_version,
        },
    )


def _dhcp_info(host: str = "1.2.3.4") -> SimpleNamespace:
    return SimpleNamespace(ip=host, hostname="eisy-abc", macaddress="0021b9012345")


async def test_ssdp_discovery_shows_user_form(hass) -> None:
    """A 6.x IoX device discovered via SSDP advances to the user step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_SSDP}, data=_ssdp_info()
    )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_ssdp_rejects_pre_6_firmware(hass) -> None:
    """SSDP for a controller advertising a non-6.x modelVersion aborts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=_ssdp_info(model_version="5.0.16C"),
    )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "unsupported_firmware"


async def test_dhcp_discovery_shows_user_form(hass) -> None:
    """A device discovered via DHCP advances to the user step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=_dhcp_info()
    )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_discovery_updates_host_of_existing_entry(hass) -> None:
    """SSDP rediscovery of an already-configured controller at a new IP
    aborts as already_configured *and* updates the stored host."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=_UUID,
        data={**_build_user_input(), CONF_HOST: "https://1.2.3.4:443"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_SSDP},
        data=_ssdp_info(host="5.6.7.8"),
    )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "https://5.6.7.8:443"


# --- reauth -----------------------------------------------------------


def _add_entry(hass) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="reauth-uuid",
        title="eisy.local",
        data=_build_user_input(),
    )
    entry.add_to_hass(hass)
    return entry


async def test_reauth_flow_success(hass) -> None:
    """Reauth with good creds updates the entry and aborts as
    reauth_successful."""
    entry = _add_entry(hass)
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == "reauth_confirm"

    with (
        _patch_validate("reauth-uuid"),
        patch(
            "custom_components.udi_iox.async_setup_entry",
            AsyncMock(return_value=True),
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {CONF_USERNAME: "new@example.com", CONF_PASSWORD: "newpass"},
        )
        await hass.async_block_till_done()
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_USERNAME] == "new@example.com"
    assert entry.data[CONF_PASSWORD] == "newpass"


async def test_reauth_flow_invalid_auth(hass) -> None:
    """Bad creds during reauth re-show the form with the error."""
    from custom_components.udi_iox.config_flow import InvalidAuth

    entry = _add_entry(hass)
    flow = await entry.start_reauth_flow(hass)
    with patch(
        "custom_components.udi_iox.config_flow.validate_input",
        AsyncMock(side_effect=InvalidAuth),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {CONF_USERNAME: "x@example.com", CONF_PASSWORD: "wrong"},
        )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {CONF_PASSWORD: "invalid_auth"}


async def test_reauth_flow_cannot_connect(hass) -> None:
    """A connection error during reauth re-shows the form with a base
    error."""
    from custom_components.udi_iox.config_flow import CannotConnect

    entry = _add_entry(hass)
    flow = await entry.start_reauth_flow(hass)
    with patch(
        "custom_components.udi_iox.config_flow.validate_input",
        AsyncMock(side_effect=CannotConnect),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {CONF_USERNAME: "x@example.com", CONF_PASSWORD: "p"},
        )
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(("raised", "errors"), CONNECT_ERRORS)
async def test_reauth_flow_translates_connect_errors(
    hass, raised: Exception, errors: dict[str, str]
) -> None:
    """A real connect error keeps the reauth form open."""
    entry = _add_entry(hass)
    flow = await entry.start_reauth_flow(hass)
    with (
        patch.object(Controller, "connect", AsyncMock(side_effect=raised)),
        patch.object(Controller, "stop", AsyncMock()) as stop,
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {CONF_USERNAME: "x@example.com", CONF_PASSWORD: "p"},
        )
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == errors
    stop.assert_awaited_once()
    await _finish_entry_flow(
        hass,
        flow["flow_id"],
        {CONF_USERNAME: "x@example.com", CONF_PASSWORD: "fixed"},
        "reauth_successful",
    )
    assert entry.data[CONF_PASSWORD] == "fixed"


# --- reconfigure --------------------------------------------------------


async def _submit_reconfigure(hass, entry: MockConfigEntry, user_input: dict) -> dict:
    flow = await entry.start_reconfigure_flow(hass)
    assert flow["step_id"] == "reconfigure"
    with patch(
        "custom_components.udi_iox.async_setup_entry", AsyncMock(return_value=True)
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], user_input
        )
        await hass.async_block_till_done()
    return result


@pytest.mark.parametrize(
    ("password", "stored"),
    [
        ({}, "swordfish"),
        ({CONF_PASSWORD: ""}, "swordfish"),
        ({CONF_PASSWORD: "n"}, "n"),
    ],
    ids=["omitted", "empty", "changed"],
)
async def test_reconfigure_updates_entry(
    hass, password: dict[str, str], stored: str
) -> None:
    """The new URL is validated and stored; the password only changes if
    one was entered."""
    entry = _add_entry(hass)
    with _patch_validate("reauth-uuid") as validate:
        result = await _submit_reconfigure(
            hass,
            entry,
            {
                CONF_HOST: "https://192.0.2.10:443",
                CONF_USERNAME: "new@example.com",
                CONF_VERIFY_SSL: True,
                **password,
            },
        )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert dict(entry.data) == {
        CONF_HOST: "https://192.0.2.10:443",
        CONF_USERNAME: "new@example.com",
        CONF_PASSWORD: stored,
        CONF_VERIFY_SSL: True,
    }
    assert validate.await_args.args[1] == dict(entry.data)


async def test_reconfigure_rejects_different_controller(hass) -> None:
    entry = _add_entry(hass)
    before = dict(entry.data)
    with _patch_validate("other-uuid"):
        result = await _submit_reconfigure(
            hass,
            entry,
            {CONF_HOST: "https://192.0.2.10:443", CONF_USERNAME: "me@example.com"},
        )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert dict(entry.data) == before


@pytest.mark.parametrize(("raised", "errors"), CONNECT_ERRORS)
async def test_reconfigure_translates_connect_errors(
    hass, raised: Exception, errors: dict[str, str]
) -> None:
    """A failed connection keeps the form open and the entry unchanged."""
    entry = _add_entry(hass)
    before = dict(entry.data)
    with patch.object(Controller, "connect", AsyncMock(side_effect=raised)):
        result = await _submit_reconfigure(
            hass,
            entry,
            {CONF_HOST: "https://192.0.2.10:443", CONF_USERNAME: "me@example.com"},
        )
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == errors
    assert dict(entry.data) == before
    await _finish_entry_flow(
        hass,
        result["flow_id"],
        {CONF_HOST: "https://192.0.2.10:443", CONF_USERNAME: "me@example.com"},
        "reconfigure_successful",
    )
    assert entry.data[CONF_HOST] == "https://192.0.2.10:443"


async def test_reconfigure_requires_url_scheme(hass) -> None:
    result = await _submit_reconfigure(
        hass,
        _add_entry(hass),
        {CONF_HOST: "192.0.2.10", CONF_USERNAME: "me@example.com"},
    )
    assert result["errors"] == {"base": "invalid_host"}
    await _finish_entry_flow(
        hass,
        result["flow_id"],
        {CONF_HOST: "https://192.0.2.10:443", CONF_USERNAME: "me@example.com"},
        "reconfigure_successful",
    )


# --- options flow -----------------------------------------------------


async def test_options_flow(hass) -> None:
    """The options flow shows the per-platform toggles and stores them."""
    from custom_components.udi_iox.const import (
        CONF_ENABLE_NETWORKING,
        CONF_ENABLE_PROGRAMS,
        CONF_ENABLE_UPGRADE,
        CONF_ENABLE_VARIABLES,
        CONF_IGNORE_STRING,
        CONF_RESTORE_LIGHT_STATE,
        CONF_SENSOR_STRING,
    )

    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="opt-uuid", data=_build_user_input()
    )
    entry.add_to_hass(hass)

    form = await hass.config_entries.options.async_init(entry.entry_id)
    assert form["type"] == data_entry_flow.FlowResultType.FORM
    assert form["step_id"] == "init"

    submitted = {
        CONF_IGNORE_STRING: "{SKIP}",
        CONF_SENSOR_STRING: "telemetry",
        CONF_RESTORE_LIGHT_STATE: True,
        CONF_ENABLE_VARIABLES: False,
        CONF_ENABLE_PROGRAMS: True,
        CONF_ENABLE_NETWORKING: True,
        CONF_ENABLE_UPGRADE: True,
    }
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], submitted
    )
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    assert entry.options == submitted


@pytest.mark.parametrize(("changed", "reloads"), [(True, 1), (False, 0)])
async def test_options_flow_reloads_on_change(
    hass, changed: bool, reloads: int
) -> None:
    """Options are read during setup, so a change needs a reload."""
    options = {
        "ignore_string": "{IGNORE ME}",
        "sensor_string": "{SENSOR}",
        "restore_light_state": False,
        "enable_variables": True,
        "enable_programs": True,
        "enable_networking": False,
        "enable_upgrade": False,
    }
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="opt-uuid", data=_build_user_input(), options=options
    )
    entry.add_to_hass(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {**options, "enable_programs": not changed}
        )
    assert reload.call_count == reloads


@pytest.mark.parametrize(
    ("options", "shown"),
    [
        ({}, True),
        ({"enable_programs": False}, False),
        ({"enable_programs": True}, True),
    ],
)
async def test_options_flow_shows_what_is_in_use(
    hass, options: dict, shown: bool
) -> None:
    """An entry without a saved value still has its programs. The form must
    not offer to turn them off when another option is changed."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="opt-uuid", data=_build_user_input(), options=options
    )
    entry.add_to_hass(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    defaults = {field.schema: field.default() for field in flow["data_schema"].schema}
    assert defaults["enable_programs"] is shown
