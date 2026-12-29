# hacs-udi-iox

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=shbatm&repository=hacs-udi-iox&category=integration)

Home Assistant custom integration for **Universal Devices eisy** controllers running **IoX 6.0+**.

## What it adds over the core `isy994` integration

- **Programs as devices** (turn this on in the [options](#configuration)): each IoX program gets buttons for Run, Run then, Run else and Stop, switches for *enabled* and *run at startup*, and sensors for its last and next run.
- **Button presses as events:** KeypadLinc buttons, RemoteLincs and similar devices become `event` entities. Every press counts, including repeats of the same button. See [Automations on button presses](#automations-on-button-presses).
- **Scene members:** opening a scene shows its member devices.
- **Suggested areas:** taken from your folders in IoX.
- **More device types without updates:** Z-Wave, Zigbee, Matter and PG3 plugin devices are set up from what the controller says about them, not from a fixed list.
- **Device settings as entities:** On Level, Ramp Rate, Backlight, Z-Wave parameters and more.
- **Live updates:** over one WebSocket connection. Edited scenes and programs update by themselves. When devices, scenes or programs are added, removed or renamed on the controller, a Repair card offers to reload.
- **Controller status:** updates, reboot, safe mode and connection state. See [Your eisy in Home Assistant](#your-eisy-in-home-assistant).

[`docs/coexistence-with-core.md`](docs/coexistence-with-core.md) compares the two per platform.

## Supported controllers

- **eisy** with IoX 6.0 or newer.
- **Polisy** with IoX 6 can be added by hand. It is end-of-life, isn't discovered automatically and isn't tested.
- **ISY-994** isn't supported. Use the core [`isy994` integration](https://www.home-assistant.io/integrations/isy994/). Both integrations can run side by side.

<!-- ha-marketplace:exclude-start -->

## Why a separate repo

`hacs-isy994` was a test channel for the core `isy994` integration. Supporting IoX 6 needed a different library (`pyisyox` 6), and moving existing users to it would have broken their ISY-994 setups. So this is a new integration with its own domain.

<!-- ha-marketplace:exclude-end -->

## Installation

### Coming from another ISY integration

- **Core `isy994`:** if you're replacing it for this controller, delete it and restart Home Assistant before you add this one. Otherwise most entity IDs end in `_2`. Entity IDs that you renamed by hand have to be renamed again.
- **The custom `hacs-isy994`** (archived): always remove it first. Delete its config entry **and** the `custom_components/isy994` folder, then restart. It needs an old `pyisyox` version, and with both installed, setup fails with `Invalid handler specified`.

### Prerequisites

- Home Assistant 2026.12 or newer.
- A **Universal Devices portal account**: the email and password for <https://my.isy.io>, with your eisy linked to it. The eisy's local admin login isn't supported.
- The **URL of your eisy**, with `https://` and the port, for example `https://eisy.local:443` or `https://192.168.1.50:443`. To check it, open `https://<your-eisy>/desc` in a browser. A certificate warning is normal.

### Install from the Marketplace

1. Open this repository in the Marketplace: [![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=shbatm&repository=hacs-udi-iox&category=integration) (or Settings → Marketplace → **Add repository** → `https://github.com/shbatm/hacs-udi-iox`, type Integration). Adding a repository that isn't in the default catalog needs the Marketplace's GitHub connection.
2. Install, then restart Home Assistant.
3. Add the integration: [![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=udi_iox) (or Settings → Devices & Services → **+ Add Integration** → search "Universal Devices IoX").

### Setup parameters

Home Assistant usually finds an eisy on your network by itself. Then the URL is already filled in.

| Parameter | Required | Description |
| --- | --- | --- |
| **URL** (`host`) | yes | The full address, e.g. `https://eisy.local:443`. |
| **Universal Devices portal email** (`username`) | yes | Your email for <https://my.isy.io>. |
| **Universal Devices portal password** (`password`) | yes | The password of that account. |
| **Verify SSL certificate** (`verify_ssl`) | no (default: off) | Leave this off unless you installed a trusted certificate on the eisy. |

Then you choose the [options](#configuration). You can change them later.

If the eisy is also offered as **Universal Devices ISY/IoX**, that is the core integration. You can ignore that one.

## Removal

1. Settings → Devices & Services → Universal Devices IoX → ⋮ → Delete (removes the config entry, its devices, and its entities).
2. Optionally uninstall it from the Marketplace (Settings → Marketplace → Universal Devices IoX → Uninstall) and restart Home Assistant.

## Configuration

Go to **Settings → Devices & Services → Universal Devices IoX → Configure**. Changes take effect right away.

| Option | Default | Description |
| --- | --- | --- |
| **Node Sensor String** (`sensor_string`) | `{SENSOR}` | A node with this text in its IoX name becomes a sensor or binary sensor, for example an I/O Linc input. The text is left out of the name in Home Assistant. |
| **Ignore String** (`ignore_string`) | `{IGNORE ME}` | Devices, programs and folders with this text in their IoX name are left out, including everything in the folder. |
| **Restore Light Brightness** (`restore_light_state`) | off | **On:** turning on a light restores its last brightness. **Off:** the device decides, using its On Level. |
| **Enable adding variables entities** (`enable_variables`) | on | Adds IoX variables as `number` entities. |
| **Enable adding program entities** (`enable_programs`) | off | Adds a device for every IoX program. Setups from before 2026.12.5 keep their setting. |
| **Enable adding network resource entities** (`enable_networking`) | off | Adds IoX network resources as buttons. |
| **Allow installing eisy upgrades from Home Assistant** (`enable_upgrade`) | off | Adds an install button to the firmware update. Read [Updates](#updates) first. |

### Changing the URL or credentials

Go to **Settings → Devices & Services → Universal Devices IoX → ⋮ → Reconfigure**. Leave the password empty to keep the current one. The URL must point to the same controller. If your portal password changed, Home Assistant asks for the new one by itself.

## Your eisy in Home Assistant

The eisy device has these entities:

| Entity | What it shows or does |
| --- | --- |
| **Firmware** | Available updates for the eisy, with release notes |
| **Reboot required** | On when an upgrade needs a reboot to finish |
| **Reboot** | Restarts the whole eisy, which takes a minute or two. Disabled by default |
| **Safe mode** | On when IoX reports that it is in safe mode |
| **Event stream** | The live connection: `connecting`, `syncing`, `connected`, `disconnected` or `login_failed`. It stays available while the eisy is offline, so you can use it for an alert. Other entities become unavailable after 90 seconds without a connection |

### Updates

One upgrade installs every package on the eisy, so there is one update entity. It shows the IoX version and mentions the other packages, such as eisy-ui. If a release is missing, use **Refresh packages** on the eisy's own **Upgrade Packages** page (newer eisy-ui versions only).

You can start the upgrade on that page. To start it from Home Assistant, turn on **Allow installing eisy upgrades from Home Assistant** in the options. Automations that install updates can then start it too.

- **Back up the eisy first.**
- **Wait until it's done.** An upgrade that includes the operating system can take up to 2 hours. Don't reboot the eisy or cut its power until it asks for a reboot.
- **Then reboot it.** Home Assistant never does this by itself. Don't restart Home Assistant before the reboot: the eisy can refuse new logins until then.
- **If the update still shows after the reboot**, the eisy is still running the old version. Contact Universal Devices.

## Automations on button presses

KeypadLinc buttons, paddles, RemoteLincs and other devices that send commands become `event` entities. Insteon buttons use Home Assistant's standard event types:

| Press | `event_type` | Extra attributes |
| --- | --- | --- |
| On / Off | `single_press` | `direction`: `up` / `down` |
| Fast On / Fast Off (double tap) | `multi_press` | `press_count`: `2`, `direction` |
| Fade Up / Fade Down (hold) | `long_press_start` | `direction` |
| Fade Stop (release after a hold) | `long_press_end` | `direction` of the fade it ends |

The `command` attribute always has the IoX command (`on`, `fast_off`, `fade_up`, …). Brighten, Dim and the events of other devices use the command name as their `event_type`.

In an automation, use one of these. Both fire on every press:

- **Button triggers** (*Button pressed*, *Button held*, *Button hold ended*) for the standard types. They fire for both directions; add a condition on `direction` to tell On from Off.
- **A device trigger** for one IoX command: Add trigger → Device, pick the device, and choose e.g. *"… was switched On"*.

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

Don't use a state trigger on `event_type`. It misses the second of two equal presses, because the value doesn't change.

### Changed event types in 2026.12.0

Insteon buttons used to report the IoX command as their `event_type` (`on`, `fast_off`, …). Device triggers still work. If a state trigger, condition or template reads `event_type`, use the `command` attribute instead, which has the same values.

## Supported devices

Everything on your controller: Insteon, Z-Wave, Zigbee, Matter and [PG3 plugins](https://www.universal-devices.com/polyglot/).

If Home Assistant has its own integration for a device that you connect through a PG3 plugin (Sonos, Hue, Ecobee, …), use that one for the device. It usually offers more. Both can run together. [`docs/supported-devices.md`](docs/supported-devices.md) lists these plugins.

## Reporting issues

Use the **Bug report** template in [GitHub Issues](https://github.com/shbatm/hacs-udi-iox/issues/new/choose), and attach these two files. Start from the integration page: [![Open your Home Assistant instance and show an integration.](https://my.home-assistant.io/badges/integration.svg)](https://my.home-assistant.io/redirect/integration/?domain=udi_iox)

### 1. Diagnostics

Open your eisy's device page, then **⋮** in the **Device info** card → **Download diagnostics**. Passwords, your portal email and the host are removed. Device names and addresses stay in.

![Download diagnostics menu on the hub device card](docs/images/download-diagnostics.png)

### 2. Debug log

Needed when a state, event or command is wrong.

1. On the integration page, click **⋮** → **Enable debug logging**.
2. Reproduce the problem. Keep it short: the log grows by several MB in a few minutes.
3. Click **⋮** → **Disable debug logging**. The log file downloads by itself.

![Enable debug logging menu on the integration page](docs/images/enable-debug-logging.png)

<!-- ha-marketplace:exclude-start -->

## Roadmap

Open issues and milestones are tracked in [GitHub Issues](https://github.com/shbatm/hacs-udi-iox/issues).

<!-- ha-marketplace:exclude-end -->
