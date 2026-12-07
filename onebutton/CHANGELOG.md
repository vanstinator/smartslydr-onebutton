# Changelog

## 0.1.1

- Match OB_7's post-provisioning nonce and independent initial press counter.
- Match the firmware's advertising Flags byte (0x06).
- Migrate saved pairing state without replacing credentials or rewinding counters.
- Expose the optional TxPower property requested by BlueZ.
- Log packet version, nonce, mode and sequence without logging the pairing secret.

## 0.1.0

- Add BlueZ GATT enrollment with the existing LycheeThings app.
- Persist pairing credentials and reserve press counters before transmission.
- Send complete authenticated manufacturer data with explicit identity addressing.
- Add ingress pairing/press controls and Home Assistant stdin actions.
- Include packet, state, radio lifecycle and HTTP tests.
