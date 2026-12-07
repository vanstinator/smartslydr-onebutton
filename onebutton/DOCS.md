# SmartSlydr OneButton

Experimental local OneButton emulator for Home Assistant OS and a USB BLE adapter.
The LycheeThings app pairs directly with this add-on. A press broadcasts the full
reconstructed OB_7 manufacturer packet, including its HMAC-derived code.

## Install on Home Assistant Blue

1. Open **Settings > Add-ons > Add-on store**.
2. Open the three-dot menu, choose **Repositories**, and add:
   `https://github.com/vanstinator/smartslydr-onebutton`.
3. Find **SmartSlydr OneButton** in the store and install it. Some Home Assistant
   releases call add-ons **Apps**.
4. Home Assistant builds the container locally and downloads its
   Python dependencies, so the first installation requires internet access.
5. Leave `adapter: hci0` if your Blue has one USB Bluetooth adapter. Start the
   add-on and select **Open Web UI**.

If the repository menu is missing, enable **Advanced mode** in your Home
Assistant user profile and reload the store. No access to `/addons` is needed.

## Pair and press

1. Stop the Mac simulator.
2. Open the add-on's web page and choose **Pair with app**. A fresh installation
   opens pairing automatically for ten minutes.
3. In LycheeThings, add a OneButton with the `OB...-07` name shown in the add-on.
   Choose its mode and door, then save. This has its own serial, derived from the
   USB adapter's identity address, and needs a new pairing.
4. Leave the phone's button configuration screen so it disconnects. Allow about
   30 seconds for the vendor's door settings synchronization.
5. Choose **Press button** in the add-on's web page.

The web page is available through Home Assistant ingress. There is no public
LAN control endpoint or automatic repeating press.

## Home Assistant button and automations

To send a press from an automation, select this add-on in the **Send input to
add-on** action. In YAML, replace `YOUR_ADDON_ID` below with the installed add-on's
ID, visible at the end of its Home Assistant page URL:

```yaml
action: hassio.addon_stdin
data:
  addon: YOUR_ADDON_ID
  input:
    command: press
```

Newer releases also expose `hassio.app_stdin`, with `app: YOUR_ADDON_ID`.
For a dashboard button, merge this into `configuration.yaml`, then reload
template entities or restart Home Assistant:

```yaml
template:
  - button:
      - name: SmartSlydr OneButton
        unique_id: smartslydr_onebutton_press
        icon: mdi:gesture-tap-button
        press:
          - action: hassio.addon_stdin
            data:
              addon: YOUR_ADDON_ID
              input:
                command: press
```

The add-on also accepts `pair` and `status` commands. Its ID includes the repository
prefix, so it is different from a local add-on installation.

## Settings and storage

- `adapter`: the local Linux adapter name, normally `hci0`.
- `press_seconds`: burst length, default 1.5 seconds.
- `battery_percent`: advertised battery value, default 100.

Pairing credentials and the next counter are saved in the add-on's private
`/data/button/onebutton.sqlite3`, with owner-only permissions. This is persistent
local storage, not the macOS Keychain. Add-on backups include these credentials.
After restoring an older backup, re-pair before pressing, because the saved
counter may have moved backward. Changing USB adapters also requires a new
identity; this version rejects silently reusing a different adapter's pairing.

Version 0.1.1 upgrades saved credentials automatically. No re-pairing is needed.
It corrects the post-pairing nonce while keeping the next unused counter. New
pairings initialize the independent press counter to 1, as in OB_7, instead of
using the provisioning value as that counter.

## Radio behavior and current limits

BlueZ publishes the GATT pairing service. Setup discovery advertisements run only
during the pairing window and stop shortly after pairing completes. A paired
add-on starts quietly. Use **Pair with app** to reopen setup discovery.
During a press, the add-on removes any setup advertisement, checks for other
advertising instances/connections, sends the complete 30-byte legacy advertising
data through Linux HCI commands, then returns to quiet idle. It requests the
adapter's public or static identity address explicitly. Modern adapters use the
extended HCI command API with legacy advertising PDUs; older adapters use legacy
HCI commands. Each command must return controller success.

The container needs the configured host network, system D-Bus access, NET_ADMIN
and NET_RAW capabilities. It uses the host's BlueZ; it does not start another
Bluetooth daemon or reset the adapter. Scanning remains enabled. Other services
can still race for the same radio, so a dedicated adapter is preferable if this
adapter is also used for active Bluetooth devices. The add-on refuses a press
while another advertisement or connection is present.

The first version does not emulate Nordic firmware updates. It advertises the
release 7 name accepted by the inspected app. It does not confirm door position
or receipt. A `button_press` event means controller acceptance, not that the door
opened. Phone enrollment has succeeded on Linux; physical radio transmission and
door acceptance still need verification on the actual Home Assistant box.

## Verification

The tests cover packet construction, independent OpenSSL
authentication values, credential persistence, interrupted pairing, counter
reservation, HCI response parsing, both radio command layouts, cleanup, and HTTP
controls. GitHub Actions also checks actual dbus-next property declarations and
builds the Docker image on Linux. Phone enrollment has succeeded on a Home
Assistant Blue. Logs show controller acceptance for several presses, but the
door did not move, including after the 0.1.1 packet-state corrections. Version
0.1.2 fixes BlueZ transmit-power writeback and stops continuous setup advertising.
These behavior changes still need an on-device test.

Original-code verification has now also passed locally: OB_7's ARM HMAC, HOTP,
manufacturer-packet builder and advertising-data encoder produced exactly the
same complete 30-byte advertisements as Python for three independent test
states, including mode 5. Only the final Nordic radio configure call was
intercepted. This validates the encoder for those states, not the physical USB
radio transmission or the door's acceptance of the saved enrollment.

### Compare an actual radio capture

Version 0.1.3 adds `manufacturer_sha256` to each press log and to last-press status.
It hashes the 23-byte manufacturer body, which is also available to a second BLE
scanner. The pairing secret is never printed.

On a Mac within range of the Home Assistant box, run:

```sh
curl -fsSL https://raw.githubusercontent.com/vanstinator/smartslydr-onebutton/main/tools/capture_press.py -o /tmp/smartslydr-capture.py
uv run --script /tmp/smartslydr-capture.py
```

Press the add-on once, then the original OneButton once. The script listens for
two minutes without connecting to devices. Compare the captured manufacturer's
SHA-256 value with the value in the add-on log. A matching fingerprint proves
the requested manufacturer bytes reached the second radio. A successful HCI
callback alone does not prove that. CoreBluetooth reports an identifier rather
than the advertiser's radio MAC address, so this Mac capture does not verify the
on-air source address.

The firmware comparison can be reproduced on a supported Unicorn host with a
locally extracted OB_7 image:

```sh
python3 -m pip install unicorn==2.1.4
python3 tools/verify_firmware.py /path/to/OB_7.bin
```

No firmware binary or enrollment credential is included in this repository.

The firmware evidence for the 0.1.1 corrections is in OB_7: startup copies flash
offset `0x7ff8` to RAM `0x200022e0`, initializing the press counter to 1. Command 1
stores its provisioned value in a separate configuration field at `0x27194`,
derives a nonce at `0x271a0`, and requests a software reset. Boot adds fifteen to
the nonce at `0x27b68`, replacing a wrapped zero with fifteen. The press builder
sets the advertising Flags byte to `0x06` at `0x2742e`.

```sh
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

If setup fails, the add-on's Log tab reports the adapter and controller command
error without logging the pairing secret. `radio_cleanup_failed` requires an
add-on restart before another press. A failed press preserves the next unused
counter. Setup discovery resumes only if an explicit pairing window remains open.
