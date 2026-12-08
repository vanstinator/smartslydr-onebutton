#pragma once

#include "protocol.h"
#include "esphome/core/component.h"
#include "esphome/core/preferences.h"
#include "esphome/components/esp32_ble/ble.h"
#include "esphome/components/esp32_ble_server/ble_server.h"
#include "esphome/components/text_sensor/text_sensor.h"

namespace esphome::smartslydr_button {

class SmartSlydrButton : public Component {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_BLUETOOTH; }
  void set_ble(esp32_ble::ESP32BLE *ble) { this->ble_ = ble; }
  void set_server(esp32_ble_server::BLEServer *server) { this->server_ = server; }
  void set_status_sensor(text_sensor::TextSensor *sensor) { this->status_sensor_ = sensor; }
  void set_pairing_timeout(uint32_t ms) { this->pairing_timeout_ = ms; }
  void set_burst_duration(uint32_t ms) { this->burst_duration_ = ms; }
  void set_battery_percent(uint8_t value) { this->battery_ = value; }
  void pair();
  void press();
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param);
  void gatts_event_handler(esp_gatts_cb_event_t event, esp_gatt_if_t interface,
                           esp_ble_gatts_cb_param_t *param);
  void ble_before_disabled_event_handler();

 protected:
  enum class Mode : uint8_t { IDLE, PAIRING, BOOT, PRESS };
  enum class Phase : uint8_t { IDLE, STOPPING, CONFIGURING, STARTING, ACTIVE };
  static constexpr size_t ATTRIBUTE_COUNT = 10;
  void create_service_();
  void add_characteristic_();
  void add_description_();
  void update_radio_();
  bool save_(const protocol::State &state);
  bool pairing_open_() const;
  void handle_read_(esp_ble_gatts_cb_param_t *param);
  void handle_write_(esp_ble_gatts_cb_param_t *param);
  void status_(const char *message);
  void fail_(const char *operation, int error);

  esp32_ble::ESP32BLE *ble_{nullptr};
  esp32_ble_server::BLEServer *server_{nullptr};
  text_sensor::TextSensor *status_sensor_{nullptr};
  ESPPreferenceObject preference_;
  protocol::State state_{};
  protocol::Packet packet_{};
  std::array<uint8_t, 6> serial_{};
  std::array<uint16_t, ATTRIBUTE_COUNT> handles_{};
  std::array<uint8_t, 31> setup_data_{};
  char name_[9]{};
  uint32_t pairing_timeout_{600000};
  uint32_t burst_duration_{875};
  uint32_t pairing_started_{0};
  uint32_t transition_started_{0};
  uint32_t press_counter_{0};
  uint32_t service_started_{0};
  uint16_t connection_{0xffff};
  std::array<uint8_t, 6> peer_{};
  std::array<uint8_t, 6> provisioning_peer_{};
  uint8_t battery_{100};
  uint8_t press_sequence_{0};
  uint8_t characteristic_index_{0};
  Mode desired_{Mode::IDLE};
  Mode current_{Mode::IDLE};
  Phase phase_{Phase::IDLE};
  bool initialized_{false};
  bool service_requested_{false};
  bool service_ready_{false};
  bool pairing_enabled_{false};
  bool reboot_pending_{false};
  bool has_provisioning_peer_{false};
};

}  // namespace esphome::smartslydr_button
