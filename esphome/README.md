# SmartSlydr OneButton for ESPHome

External component for an ESP32 running ESP-IDF and ESPHome 2026.11.2. It uses
ESPHome's BLE stack/server, preferences, template buttons, and diagnostic text sensor.
The custom GATT attribute table responds only after validating and storing writes.

Add the following directly to an existing device's YAML, retaining its Wi-Fi,
API, and OTA settings. The behavior settings and software buttons remain editable
in Device Builder; only the component's C++ implementation comes from GitHub.

```yaml
external_components:
  - source:
      type: git
      url: https://github.com/vanstinator/smartslydr-onebutton
      ref: main
      path: esphome/components
    components: [smartslydr_button]
    refresh: 0s

smartslydr_button:
  id: onebutton
  pairing_timeout: 10min
  burst_duration: 875ms
  battery_percent: 100
  status:
    name: OneButton status

button:
  - platform: template
    name: OneButton Press
    icon: mdi:gesture-tap-button
    on_press:
      - smartslydr_button.press: onebutton
  - platform: template
    name: OneButton Pair
    icon: mdi:bluetooth-connect
    entity_category: config
    on_press:
      - smartslydr_button.pair: onebutton
```

Install wirelessly from Device Builder. On its first boot, the device advertises
as `OBxxx-07` for ten minutes. In LycheeThings, configure a OneButton for the door
and choose the intended grid slot. The ESP32 accepts that slot, the ten-byte
secret, and the four-byte provisioning value. No secret needs to be entered in YAML.
Pairing state is committed to the device's NVS before the final ATT success response.
Two seconds later it reboots, disconnecting the phone, and sends the firmware's
startup manufacturer packet. Received provisioning does not confirm door enrollment.

After pairing, use **OneButton Press** on the ESPHome device in Home Assistant,
or the device's existing ESPHome web page. Use **OneButton Pair** to reopen setup.
These are software buttons. No GPIO configuration is needed. Nothing sends
periodic presses. A press while the phone is connected is rejected.

## Protocol behavior

- CC01 (`LED` descriptor), CC02 (`Temp`), and CC03 (`SERIAL`) have the original UUIDs.
- CC01 supports profile byte 1, the normal OneButton profile. Other profiles are rejected.
- CC02 accepts the observed provisioning sequence: slot, secret, then seed.
- The six-byte serial is the MSB-first static-random address used in both advertising modes.
  It is derived from this ESP32's own BLE address, with static-random address bits set.
- Both slot bytes come from provisioning. There is no hardcoded slot or slot override.
- Full 30-byte legacy press advertisements match the original OB_7 encoder fixtures.
- HMAC-SHA1, truncation, nonce derivation, sequence, and counter match the Python model.
- Counter/sequence/nonce persist across OTA and power loss, as in the Python model.
  Unlike the vendor firmware's software-reset path, routine ESPHome restarts do not
  reset the press counter or advance its nonce.
- Paired boots send the original startup template, not an authenticated button press.
  Startup does not consume a press counter. After the short burst the radio stays silent.
- No pairing secret or complete provisioning command is logged. Press logs contain
  slot, nonce, counter, sequence, and a SHA256 fingerprint for external-radio comparison.
- ESPHome Wi-Fi/API/OTA remain active. No Bluetooth proxy, beacon, Improv BLE, or other
  advertising owner may share this component's legacy advertiser.
- Nordic DFU is not implemented. Update this device with ESPHome OTA.

## Known radio differences

The interval is 175 ms and the press PDU is legacy `ADV_NONCONN_IND`, matching OB_7.
The original ESP32's BLE 4.2 API has no maximum-advertising-event count, so the default
875 ms burst approximates the firmware's five-event burst. Exact event count is not
claimed. Its power levels are in 3 dB steps, so it requests -3 dBm, closest to the
firmware's -4 dBm. Controller acceptance does not confirm the door acted.

Optional settings, in the existing `smartslydr_button` block:

```yaml
smartslydr_button:
  id: onebutton
  pairing_timeout: 10min
  burst_duration: 875ms
  battery_percent: 100
  status:
    name: OneButton status
```

The original firmware findings are being audited independently. The missing startup
burst is a confirmed behavioral difference, not a demonstrated explanation for the
Linux prototype failing to open the door.

## Development

```sh
python esphome/tests/test_protocol.py
esphome config esphome/test-device.yaml
esphome compile esphome/test-device.yaml
```

The native C++ tests use OpenSSL for HMAC and compare the component with the Python
encoder and packet fixtures captured by executing OB_7. Vendor binaries are not
included in this repository. Native tests require a C++17 compiler and OpenSSL
development headers discoverable by `pkg-config`.
