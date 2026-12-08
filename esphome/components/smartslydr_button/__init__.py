"""SmartSlydr OneButton provisioning and authenticated local advertisements."""

from esphome import automation
import esphome.codegen as cg
import esphome.config_validation as cv
import esphome.final_validate as fv
from esphome.components import esp32_ble, esp32_ble_server, text_sensor
from esphome.const import CONF_ID

AUTO_LOAD = ["esp32_ble", "esp32_ble_server", "text_sensor"]
DEPENDENCIES = ["esp32"]
CONFLICTS_WITH = ["bluetooth_proxy", "esp32_ble_beacon", "improv_ble"]
MULTI_CONF = False

ns = cg.esphome_ns.namespace("smartslydr_button")
SmartSlydrButton = ns.class_("SmartSlydrButton", cg.Component)
CONF_SERVER_ID = "server_id"
CONF_PAIRING_TIMEOUT = "pairing_timeout"
CONF_BURST_DURATION = "burst_duration"
CONF_BATTERY_PERCENT = "battery_percent"
CONF_STATUS = "status"

CONFIG_SCHEMA = cv.Schema({
    cv.GenerateID(): cv.declare_id(SmartSlydrButton),
    cv.GenerateID(esp32_ble.CONF_BLE_ID): cv.use_id(esp32_ble.ESP32BLE),
    cv.GenerateID(CONF_SERVER_ID): cv.use_id(esp32_ble_server.BLEServer),
    cv.Optional(CONF_PAIRING_TIMEOUT, default="10min"): cv.All(
        cv.positive_time_period_milliseconds,
        cv.Range(min=cv.TimePeriod(seconds=5), max=cv.TimePeriod(minutes=30))),
    cv.Optional(CONF_BURST_DURATION, default="875ms"): cv.All(
        cv.positive_time_period_milliseconds,
        cv.Range(min=cv.TimePeriod(milliseconds=175), max=cv.TimePeriod(seconds=5))),
    cv.Optional(CONF_BATTERY_PERCENT, default=100): cv.int_range(min=0, max=100),
    cv.Optional(CONF_STATUS): text_sensor.text_sensor_schema(entity_category="diagnostic"),
}).extend(cv.COMPONENT_SCHEMA)


def validate_full_config(config):
    esp32_ble.validate_variant(config)
    full = fv.full_config.get()
    # This component owns the legacy advertiser. Other service owners can refresh it.
    if full.get("esp32_ble", {}).get("advertising", False):
        raise cv.Invalid("smartslydr_button requires esp32_ble.advertising: false")
    server = full.get("esp32_ble_server", {})
    if server.get("manufacturer_data") or any(s.get("advertise") for s in server.get("services", [])):
        raise cv.Invalid("smartslydr_button must be the only BLE advertising owner")
    if full.get("esp32_hosted"):
        raise cv.Invalid("smartslydr_button currently requires the ESP32's native BLE radio")
    return config


FINAL_VALIDATE_SCHEMA = validate_full_config


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    parent = await cg.get_variable(config[esp32_ble.CONF_BLE_ID])
    server = await cg.get_variable(config[CONF_SERVER_ID])
    cg.add(var.set_ble(parent))
    cg.add(var.set_server(server))
    cg.add(server.set_advertising_required(False))
    cg.add(server.set_max_clients(1))
    esp32_ble.register_gap_event_handler(parent, var)
    esp32_ble.register_gatts_event_handler(parent, var)
    esp32_ble.register_ble_status_event_handler(parent, var)
    cg.add(var.set_pairing_timeout(config[CONF_PAIRING_TIMEOUT]))
    cg.add(var.set_burst_duration(config[CONF_BURST_DURATION]))
    cg.add(var.set_battery_percent(config[CONF_BATTERY_PERCENT]))
    if CONF_STATUS in config:
        sensor = await text_sensor.new_text_sensor(config[CONF_STATUS])
        cg.add(var.set_status_sensor(sensor))


ACTION_SCHEMA = automation.maybe_simple_id({cv.GenerateID(): cv.use_id(SmartSlydrButton)})
automation.register_apply_action(
    "smartslydr_button.press", ACTION_SCHEMA, automation.ApplyCall("press()"))
automation.register_apply_action(
    "smartslydr_button.pair", ACTION_SCHEMA, automation.ApplyCall("pair()"))
