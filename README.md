# SmartSlydr OneButton for Home Assistant

Pair a virtual OneButton with the LycheeThings app and trigger local Bluetooth
presses from Home Assistant. Supports Home Assistant Blue with a compatible USB
BLE adapter, as well as other aarch64/amd64 Home Assistant OS installations.

## Install

1. In Home Assistant, open **Settings > Add-ons > Add-on store**.
2. Select the three-dot menu, then **Repositories**.
3. Add `https://github.com/vanstinator/smartslydr-onebutton`.
4. Find **SmartSlydr OneButton**, install it, then start it.
5. Select **Open Web UI**, choose **Pair with app**, and enroll the displayed
   `OB...-07` button using LycheeThings.

Some Home Assistant releases call add-ons **Apps**. If needed, enable Advanced
mode in your user profile to access the repository menu.

No file upload or access to the Home Assistant filesystem is required.

## First test

Stop the Mac prototype. This add-on has a different serial, based on the USB
adapter's address, so pair it as a new button. After saving, leave the app's
configuration screen, allow about 30 seconds for synchronization, and choose
**Press button** in the add-on's web page.

This is an experimental implementation based on inspected OneButton firmware.
Unit and HTTP tests pass; Linux phone enrollment, radio transmission, and door
acceptance still require testing on actual hardware. It does not report door
position or emulate Nordic firmware updates.

See [the add-on documentation](onebutton/DOCS.md) for automation actions, storage,
adapter sharing limits and troubleshooting.

## ESPHome ESP32 component

The ESP32 implementation is in [esphome/README.md](esphome/README.md), with
pairing through LycheeThings and software **OneButton Press** / **OneButton Pair**
controls exposed through ESPHome.
