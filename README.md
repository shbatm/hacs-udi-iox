# hacs-udi-iox

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=shbatm&repository=hacs-udi-iox&category=integration)

Home Assistant custom integration for **Universal Devices eisy** controllers running **IoX 6.0+**.

## What's new vs. the core `isy994` integration

If you've used HA's built-in `isy994` for years, the things this integration adds on top:

- **IoX programs are first-class HA devices.** Each program (and program folder) becomes its own device with `Run` / `Run Then` / `Run Else` / `Stop` / `Enable` / `Disable` buttons, an enable switch, a *Run at startup* toggle, and `Last Run` / `Last Finished` / `Next Scheduled Run` timestamp sensors. Triggering and observing IoX programs no longer requires a status program + actions program pair plus YAML.
- **Native event entities for keypad / scene buttons.** KeypadLinc accessory buttons, RemoteLincs, and any nodedef with a `cmds.sends` list become `event.*` entities exposed through HA's device-trigger UI — no `udi_iox_control` bus events, no listening for raw control codes. Fires on every press, including same-type repeats. Replaces the legacy `sensor.<keypad>_<letter>` integer-state hack.
- **Scene members in the more-info dialog.** Each IoX scene (group) publishes its member nodes through HA's group framework, so opening a scene lists its member lights / switches / fans inline (mixed domains, same UX as a HA light group). Core `isy994` exposes scenes as bare switches with no member visibility. (Hidden member entities are omitted by HA's frontend, as with any group.)
- **Suggested area from your IoX folder layout.** Organize nodes or programs into folders on the controller (`Kitchen`, `Garage`, …) and HA pre-fills each device's *Suggested Area* from the immediate parent folder.
- **Dynamic device support.** Core `isy994` carries several hardcoded type-prefix tables to decide which HA platform each Insteon device belongs on — adding a new device class meant editing the integration. This integration reads each device's **nodedef from the controller** (the wire shape: accepts / sends / properties / editors). Insteon devices land on the same baseline platforms as core, but Z-Wave, Zigbee, Matter, and any PG3 node-server plugin all classify themselves automatically with no integration update needed.
- **Z-Wave / Insteon configurables as native HA entities.** On Level, Ramp Rate, Backlight, ramp/scene values, Z-Wave configuration parameters — anything the controller publishes as an editor surfaces as a `number` / `select` / `switch` entity (no service calls, no YAML).
- **WebSocket-only event stream + Repair-card lifecycle UX.** State updates ride a single WebSocket; entity availability follows WS health. New / removed / renamed devices on the controller surface as Repair cards prompting a reload instead of being silently missed.

> **Side-by-side notes:** the two integrations register distinct domains (`isy994` vs. `udi_iox`) and coexist on the same HA instance — useful for ISY-994 + eisy mixed setups. See [`docs/coexistence-with-core.md`](docs/coexistence-with-core.md) for a per-platform comparison.

## Legacy Hardware Scope

If you have ISY-994 hardware, use the existing Home Assistant core [`isy994` integration](https://www.home-assistant.io/integrations/isy994/) (which stays on `pyisy` 3.x). The two integrations register distinct domains and coexist on the same HA instance.

The earlier-generation **Polisy** controller is end-of-life and no longer a target for this integration — the SSDP / DHCP discovery matchers have been narrowed to eisy. Polisy users can still configure the integration manually (the IoX 6 protocol is the same), but auto-discovery won't surface a Polisy on the network.

<!-- ha-marketplace:exclude-start -->

## Why a separate repo

`hacs-isy994` was a stable beta-testing channel for the upstream `isy994` integration which served its purpose, but I no longer want to maintain legacy hardware support for Home Assistant's core `isy994` and try to maintain both new features and legacy support in another repo. The eisy / IoX-6+ rewrite is a clean break: different library (`pyisyox` v6 with JWT/portal auth, WebSocket-only, classifier-driven entity routing, ergonomic Node wrappers). Forcing existing `hacs-isy994` users onto that rewrite would regress their working ISY-994 setups, so this is a new repo with a new domain.

<!-- ha-marketplace:exclude-end -->

## Installation

> **IF YOU ARE USING THE CORE ISY994 INTEGRATION:** While they can co-exist side-by-side, you may wish to remove that integration before adding this one. For the large portion of entities that overlap, they will try to get the same `entity_id` and you will end up with everything suffixed with `domain.*_2`. To keep your dashboards intact as much as possible, remove the `isy994` integration, restart HA once (needed for installing this repo anyways) and then add this integration to restore the entities. Any `entity_id` that you manually renamed on the old integration will need to be renamed again.
>
> **IF YOU HAVE THE `hacs-isy994` HACS CUSTOM COMPONENT INSTALLED (not the same as HA's built-in `isy994` integration above):** remove it first — it's now archived. Unlike the built-in `isy994` integration, `hacs-isy994` pins an old `pyisyox` release that's incompatible with this integration's, and HA installs Python dependencies into one shared environment shared by every integration. With both installed, whichever loads last on a restart silently re-pins `pyisyox` out from under the other, and this integration's config flow fails with `Invalid handler specified` (log shows `cannot import name 'Controller' from 'pyisyox'`). Delete the `hacs-isy994` config entry **and** its `custom_components/isy994` folder, restart HA, then install this integration.

### Prerequisites

Before starting the setup flow, gather:

- A **Universal Devices portal account** (the same email + password you use to sign in at <https://my.isy.io>). The eisy on IoX 6+ authenticates against the portal — local admin credentials are not supported (Universal Devices is retiring local login).
  - If you don't have a portal account, follow the "Sign up" link on <https://my.isy.io> and link your controller there first.
- The **base URL of your eisy**, including the scheme and port. Examples:
  - `https://eisy.local:443` (default portal-mode port on the local network)
  - `https://192.168.1.50:443` (by IP)
  - `https://eisy.example.com:443` (with a non-default hostname)

  The default port for portal (JWT) auth is `443`. Visit `https://<your-controller>/desc` in a browser to confirm the controller responds — if you get a self-signed-cert warning, that's normal.

### Install from the Marketplace

Requires Home Assistant 2026.12 or newer. Starting with 2026.11, Home Assistant's built-in **Marketplace** (Settings → Marketplace) replaces HACS, which no longer installs on these versions.

1. Open this repository in the Marketplace: [![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=shbatm&repository=hacs-udi-iox&category=integration) (or Settings → Marketplace → **Add repository** → `https://github.com/shbatm/hacs-udi-iox`, type Integration). Adding a repository that isn't in the default catalog needs the Marketplace's GitHub connection.
2. Install, then restart Home Assistant.
3. Add the integration: [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=udi_iox) (or Settings → Devices & Services → **+ Add Integration** → search "Universal Devices IoX").

### Setup parameters

The initial setup flow asks for the following. HA also recognises eisy controllers via SSDP and DHCP discovery — if your controller is on the same network as HA, the integration usually surfaces it automatically and prefills the `host` field; you only need to enter credentials.

| Parameter | Required | Description |
| --- | --- | --- |
| **URL** (`host`) | yes | The full controller URL, e.g. `https://eisy.local:443`. Use the same URL you'd open in a browser. |
| **Universal Devices portal email** (`username`) | yes | The email you registered at <https://my.isy.io>. |
| **Universal Devices portal password** (`password`) | yes | The password for that portal account. |
| **Verify SSL certificate** (`verify_ssl`) | no (default: off) | Leave **off** unless you've installed a CA-trusted certificate on the controller — eisys ship with a self-signed cert that will fail verification. |

After the credentials step the flow lands on the **Options** step (the same form is later available via the integration card's **Configure** button — see [Configuration](#configuration) below).

## Removal

1. Settings → Devices & Services → Universal Devices IoX → ⋮ → Delete (removes the config entry, its devices, and its entities).
2. Optionally uninstall it from the Marketplace (Settings → Marketplace → Universal Devices IoX → Uninstall) and restart Home Assistant.

## Configuration

All of these are revisitable at any time via **Settings → Devices & Services → Universal Devices IoX → Configure**. Changing them triggers a reload, so the new values take effect immediately.

| Option | Default | Description |
| --- | --- | --- |
| **Node Sensor String** (`sensor_string`) | `{SENSOR}` | A node whose IoX name contains this exact string is forced onto the (binary) sensor platform instead of its classifier-assigned one (e.g. a generic Insteon I/O Linc input). The marker is matched verbatim **and stripped from the HA device/entity name** (so `Garbage Disposal {SENSOR}` → `Garbage Disposal`). Use a distinctive bracketed marker — the bracketed default avoids matching node-server entities that legitimately contain the word "sensor". |
| **Ignore String** (`ignore_string`) | `{IGNORE ME}` | Any device, **program, or folder** whose IoX name contains this substring is skipped entirely — no entity/device is created. Add the substring to a node's, program's, or folder's name in the eisy admin UI to hide it (and everything under a folder) from HA without deleting it from the controller. |
| **Restore Light Brightness** (`restore_light_state`) | off | When **on**, turning a light on from HA restores the previous brightness instead of using the device's built-in On Level (Insteon `OL`). When **off**, the device decides the start level — usually the right call for Insteon switches with a configured On Level. |
| **Enable adding variables entities** (`enable_variables`) | on | When **off**, IoX variables (Integer + State) are not exposed as `number` entities. Turn off if you have many variables and only use them inside IoX programs (faster startup). |
| **Enable adding program entities** (`enable_programs`) | on | When **off**, IoX programs are not exposed as switches / covers / locks / etc. Turn off if you don't drive IoX programs from HA. |
| **Enable adding network resource entities** (`enable_networking`) | off | When **on**, IoX network resources (HTTP / TCP / UDP triggers configured under Network → Network Resources in the admin UI) are surfaced as buttons. |
| **Allow installing eisy upgrades from Home Assistant** (`enable_upgrade`) | off | When **on**, the firmware update entity gets an install button. See [Updates](#updates). |

### Changing the URL or credentials

If your eisy gets a new IP address or hostname, go to **Settings → Devices & Services → Universal Devices IoX → ⋮ → Reconfigure**. You can change the URL, portal login and SSL verification there. Leave the password empty to keep the current one. The new URL must point to the same controller, so your devices and entities are kept.

### Reauthentication

If you change your Universal Devices portal password the integration will detect the failed login the next time it has to sign in and surface a Repair card prompting you to reauthenticate. The reauth flow asks for the username + password only — the host stays as-is.

### Event stream status

The eisy device has a diagnostic **Event stream** sensor that shows the live connection to the controller: `connecting`, `syncing`, `connected`, `disconnected` or `login_failed`. It changes right away and stays available while the eisy is offline, so you can use it in an automation that alerts you. Other entities become unavailable only after 90 seconds without a connection.

### Updates

The eisy device has a **Firmware** update entity. One upgrade on the eisy installs every package, so there is one entity: it shows the IoX version and mentions the other packages, such as eisy-ui. Its release notes cover every version you don't have yet. A **Reboot required** sensor turns on when an upgrade needs a reboot to finish. If the eisy still runs the old version after an upgrade, the entity keeps showing the update and the sensor stays on. If a reboot doesn't help, contact Universal Devices.

By default you start the upgrade from the eisy's own **Upgrade Packages** page. To start it from the update entity instead, turn on **Allow installing eisy upgrades from Home Assistant** in the options. Back up the eisy first: one upgrade installs every package, and automations that install updates can start it too. An upgrade that includes the operating system can take up to 2 hours, and the eisy must not be rebooted until it asks for it. Home Assistant never reboots it by itself.

The **Reboot** button restarts the whole eisy, which takes a minute or two. It is disabled by default; enable it on the eisy's device page. It refuses to reboot during an upgrade. **Don't restart Home Assistant between an upgrade and the reboot:** the eisy can refuse new logins until it has rebooted, so Home Assistant couldn't connect to it again.

A **Safe mode** sensor turns on when IoX reports that it is in safe mode.

The entity shows what the eisy knows about, so if a release is missing, use **Refresh packages** on the eisy's **Upgrade Packages** page first (newer eisy-ui versions only).

## Automations on button presses

Insteon KeypadLinc buttons (and any nodedef with a `cmds.sends` list —
most Insteon load/dimmer controls and many PG3 plugin sources) are exposed
as `event` entities. Each press updates the entity's state timestamp and
sets its `event_type` attribute.

**Insteon paddles, keypad buttons and RemoteLincs** use Home Assistant's
standard button event types, the same mapping as the core `isy994`
integration:

| Press | `event_type` | Extra attributes |
| --- | --- | --- |
| On / Off | `single_press` | `direction`: `up` / `down` |
| Fast On / Fast Off (double tap) | `multi_press` | `press_count`: `2`, `direction` |
| Fade Up / Fade Down (hold) | `long_press_start` | `direction` |
| Fade Stop (release after a hold) | `long_press_end` | `direction` of the fade it ends |

Every event also carries the IoX command in the `command` attribute
(`on`, `off`, `fast_on`, `fast_off`, `fade_up`, `fade_down`, `fade_stop`,
…). Commands with no standard equivalent (`brighten` / `dim`) and other
nodes (motion sensors, EZIO inputs, PG3 plugin nodes, …) keep the command
name as their `event_type`.

**Use Home Assistant's button triggers** (*Button pressed* with a number
of presses, *Button held*, *Button hold ended*) for the standard types, or
**a device trigger** for a specific IoX command: Settings → Automations &
Scenes → Create Automation → When → Add trigger → Device, pick the
KeypadLinc / SwitchLinc / etc., and choose e.g. *"… was switched On"*.
Both fire on every press, even when the previous press was the same.

Equivalent YAML for the device trigger:

```yaml
trigger:
  - platform: device
    domain: udi_iox
    device_id: <copy from the UI>
    entity_id: event.hallway_keypad_b
    type: "on"
action:
  - service: light.toggle
    target:
      entity_id: light.kitchen_main
```

The button triggers fire for both paddle directions; add a condition on
the `direction` attribute (or use the device trigger) to tell On from Off.

**Why not a state trigger?** A state trigger configured with `attribute:
event_type` only fires when the attribute *changes*: pressing the same
button twice in a row produces the same value both times, so the second
press is silently dropped. The triggers above fire on every press.

### Migrating from the old event types

Before this change, Insteon buttons reported the IoX command name itself
as the `event_type` (`event_type: "on"`, `"fast_off"`, …).

- **Device triggers: no change needed.** They match on the IoX command,
  which every event still carries in `command`.
- **State triggers, conditions and templates that read `event_type`**
  need updating. Either switch the attribute name — `event_type: "on"`
  becomes `command: "on"` — or move to the standard types, e.g.
  `event_type: single_press` plus `direction: up`.
- The `command` attribute is a stable alias for the old names and isn't
  scheduled for removal; new automations should prefer the standard types
  or the button triggers.

## Supported devices

The integration surfaces every device on your controller — Insteon, Z-Wave, Zigbee, Matter, and any [PG3 node-server plugin](https://www.universal-devices.com/polyglot/) you have installed. HA platform routing is driven by `pyisyox`'s classifier reading each device's nodedef, not a hard-coded table.

If you bridge a device through a PG3 plugin **and** Home Assistant has a first-party integration for that same device (Sonos, Hue, Rachio, Roku, Plex, Ecobee, Shelly, WLED, etc.), install HA's native integration directly. It will almost always be the better source of truth — local-push state, manufacturer-aware quirks, more device-specific features. The two coexist fine: this integration still exposes the device's IoX-side state (useful if your IoX programs reference the device), and the native integration handles the device itself.

See [`docs/supported-devices.md`](docs/supported-devices.md) for the full list of PG3 plugins with HA-native equivalents, the cases where the IoX path is the right call, and roadmap notes for the platforms still to come.

## Reporting issues

Bug reports go through [GitHub Issues](https://github.com/shbatm/hacs-udi-iox/issues/new/choose) — the **Bug report** template walks you through the diagnostics + debug-log attachments most issues need. Two things to grab before you file:

### 1. Diagnostics file

Captures a redacted snapshot of what the integration sees: nodes, programs, variables, WebSocket health, and the entry's options. It's the fastest way to confirm the wire shape of whatever's misbehaving. ([HA docs on diagnostics](https://www.home-assistant.io/integrations/diagnostics/))

1. Open the integration: [![Open your Home Assistant instance and show an integration.](https://my.home-assistant.io/badges/integration.svg)](https://my.home-assistant.io/redirect/integration/?domain=udi_iox)
2. Click on the hub device (e.g. *IoX-Testing*, your eisy's name).
3. On the hub device page, click **⋮** in the **Device info** card → **Download diagnostics**.

   ![Download diagnostics menu on the hub device card](docs/images/download-diagnostics.png)

4. Attach the `.json` file to the issue.

PII (passwords, portal email, host) is redacted; node addresses and names stay verbatim so triage keeps context.

### 2. Debug log

Required for any state / event / command bug — the integration emits per-event lines at `DEBUG` so we can see which control / property a bad reading came in on. ([HA docs on enabling debug logging](https://www.home-assistant.io/docs/configuration/troubleshooting/#enabling-debug-logging))

1. Open the integration: [![Open your Home Assistant instance and show an integration.](https://my.home-assistant.io/badges/integration.svg)](https://my.home-assistant.io/redirect/integration/?domain=udi_iox)
2. Click **⋮** in the top-right corner of the integration page → **Enable debug logging**.

   ![Enable debug logging menu on the integration page](docs/images/enable-debug-logging.png)

3. **Reproduce the bug** — toggle the broken switch, fire the program, etc.
4. Click **⋮** → **Disable debug logging** — HA automatically downloads the captured log file.
5. Attach the file to the issue.

Debug logging captures every WebSocket frame plus REST request, so keep the reproduction window short — even a few minutes generates several MB.

<!-- ha-marketplace:exclude-start -->

## Roadmap

Open issues and milestones are tracked in [GitHub Issues](https://github.com/shbatm/hacs-udi-iox/issues).

<!-- ha-marketplace:exclude-end -->
