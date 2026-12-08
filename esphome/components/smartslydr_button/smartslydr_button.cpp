#include "smartslydr_button.h"

#include "esphome/core/application.h"
#include "esphome/core/log.h"
#include <esp_bt.h>
#include <mbedtls/md.h>
#include <mbedtls/sha256.h>
#include <algorithm>
#include <cinttypes>
#include <cstdio>

namespace esphome::smartslydr_button {

static const char *const TAG = "smartslydr_button";
static constexpr size_t LED_VALUE = 2;
static constexpr size_t CONFIG_VALUE = 5;
static constexpr size_t SERIAL_VALUE = 8;

static bool hmac_sha1(const uint8_t *key, size_t key_size, const uint8_t *message,
                      size_t message_size, uint8_t *digest) {
  const auto *info = mbedtls_md_info_from_type(MBEDTLS_MD_SHA1);
  return info != nullptr && mbedtls_md_hmac(info, key, key_size, message, message_size, digest) == 0;
}

void SmartSlydrButton::status_(const char *message) {
  if (this->status_sensor_ != nullptr)
    this->status_sensor_->publish_state(message);
}

void SmartSlydrButton::fail_(const char *operation, int error) {
  ESP_LOGE(TAG, "%s failed: %d. Restart the device before retrying", operation, error);
  this->status_(operation);
  this->mark_failed();
  // Request a stop even after a timed-out start: never leave a press running indefinitely.
  if (this->ble_->is_active())
    esp_ble_gap_stop_advertising();
}

void SmartSlydrButton::setup() {
  this->preference_ = global_preferences->make_preference<protocol::State>(0x534c5901, true);
  protocol::State saved{};
  if (this->preference_.load(&saved)) {
    if (saved.magic != protocol::STATE_MAGIC || saved.profile != 1 || saved.paired > 1 ||
        saved.pending > 1 || saved.pending_has_secret > 1 || saved.counter == 0) {
      this->fail_("Invalid stored pairing", -1);
      return;
    }
    this->state_ = saved;
  }
  this->status_("Starting BLE");
}

bool SmartSlydrButton::save_(const protocol::State &next) {
  if (!this->preference_.save(&next) || !global_preferences->sync()) {
    this->fail_("Pairing storage", -1);
    return false;
  }
  this->state_ = next;
  return true;
}

bool SmartSlydrButton::pairing_open_() const {
  return this->pairing_enabled_ && uint32_t(millis() - this->pairing_started_) < this->pairing_timeout_;
}

void SmartSlydrButton::pair() {
  if (this->is_failed() || !this->service_ready_ || this->reboot_pending_ ||
      this->desired_ == Mode::PRESS || this->current_ == Mode::PRESS ||
      this->desired_ == Mode::BOOT || this->current_ == Mode::BOOT) {
    ESP_LOGW(TAG, "Pair rejected: BLE is busy or not ready");
    return;
  }
  // Explicitly starting pairing abandons any incomplete transaction, retaining active credentials.
  auto next = this->state_;
  next.pending = next.pending_has_secret = next.pending_slot = 0;
  next.pending_secret.fill(0);
  if (!this->save_(next))
    return;
  this->has_provisioning_peer_ = false;
  this->pairing_started_ = millis();
  this->pairing_enabled_ = true;
  this->desired_ = Mode::PAIRING;
  this->status_("Pairing open");
  ESP_LOGI(TAG, "pairing_opened name=%s seconds=%" PRIu32, this->name_, this->pairing_timeout_ / 1000);
}

void SmartSlydrButton::press() {
  if (this->is_failed() || !this->service_ready_ || this->connection_ != 0xffff ||
      this->reboot_pending_ || !this->state_.paired || this->state_.pending ||
      this->desired_ == Mode::PRESS || this->current_ == Mode::PRESS ||
      this->desired_ == Mode::BOOT || this->current_ == Mode::BOOT) {
    ESP_LOGW(TAG, "Press rejected: finish pairing and close the phone's button setup first");
    return;
  }
  if (!protocol::press_packet(this->state_, this->battery_, hmac_sha1, this->packet_)) {
    ESP_LOGE(TAG, "Packet generation failed or counter exhausted");
    this->status_("Packet generation failed");
    return;
  }
  this->press_counter_ = this->state_.counter;
  this->press_sequence_ = this->state_.sequence;
  auto next = this->state_;
  protocol::advance(next);
  // Commit the next counter before giving this packet to the radio.
  if (!this->save_(next))
    return;
  this->pairing_enabled_ = false;
  this->desired_ = Mode::PRESS;
  this->status_("Sending press");
}

void SmartSlydrButton::create_service_() {
  esp_gatt_srvc_id_t service{};
  service.is_primary = true;
  service.id.inst_id = 0x53;
  service.id.uuid.len = ESP_UUID_LEN_128;
  std::copy(protocol::SERVICE_UUID.begin(), protocol::SERVICE_UUID.end(), service.id.uuid.uuid.uuid128);
  this->service_requested_ = true;
  this->service_started_ = millis();
  // ESPHome deep-copies CREATE/ADD_CHAR events. Its queue doesn't copy bulk-table handle arrays.
  const esp_err_t error = esp_ble_gatts_create_service(this->server_->get_gatts_if(), &service,
                                                      ATTRIBUTE_COUNT);
  if (error != ESP_OK)
    this->fail_("GATT service creation", error);
}

void SmartSlydrButton::add_characteristic_() {
  esp_bt_uuid_t uuid{};
  uuid.len = ESP_UUID_LEN_128;
  std::copy(protocol::SERVICE_UUID.begin(), protocol::SERVICE_UUID.end(), uuid.uuid.uuid128);
  uuid.uuid.uuid128[12] = this->characteristic_index_ + 1;
  uuid.uuid.uuid128[13] = 0xcc;
  static uint8_t zero = 0;
  const bool serial = this->characteristic_index_ == 2;
  const esp_gatt_perm_t permissions = serial ? ESP_GATT_PERM_READ :
                                              ESP_GATT_PERM_READ | ESP_GATT_PERM_WRITE;
  const esp_gatt_char_prop_t properties = serial ? ESP_GATT_CHAR_PROP_BIT_READ :
                                                  ESP_GATT_CHAR_PROP_BIT_READ | ESP_GATT_CHAR_PROP_BIT_WRITE;
  esp_attr_value_t value{};
  value.attr_max_len = this->characteristic_index_ == 1 ? 12 : serial ? 6 : 1;
  value.attr_len = 1;
  value.attr_value = &zero;
  esp_attr_control_t control{};
  control.auto_rsp = ESP_GATT_RSP_BY_APP;
  const esp_err_t error = esp_ble_gatts_add_char(this->handles_[0], &uuid, permissions,
                                               properties, &value, &control);
  if (error != ESP_OK)
    this->fail_("GATT characteristic creation", error);
}

void SmartSlydrButton::add_description_() {
  esp_bt_uuid_t uuid{};
  uuid.len = ESP_UUID_LEN_16;
  uuid.uuid.uuid16 = ESP_GATT_UUID_CHAR_DESCRIPTION;
  static uint8_t led_description[] = "LED";
  static uint8_t config_description[] = "Temp";
  static uint8_t serial_description[] = "SERIAL";
  const uint16_t length = this->characteristic_index_ == 0 ? 3 :
                           this->characteristic_index_ == 1 ? 4 : 6;
  esp_attr_value_t value{};
  value.attr_len = value.attr_max_len = length;
  value.attr_value = this->characteristic_index_ == 0 ? led_description :
                     this->characteristic_index_ == 1 ? config_description : serial_description;
  esp_attr_control_t control{};
  control.auto_rsp = ESP_GATT_AUTO_RSP;
  const esp_err_t error = esp_ble_gatts_add_char_descr(this->handles_[0], &uuid,
                                                     ESP_GATT_PERM_READ, &value, &control);
  if (error != ESP_OK)
    this->fail_("GATT description creation", error);
}

void SmartSlydrButton::loop() {
  if (this->is_failed() || !this->ble_->is_active() || !this->server_->is_running())
    return;
  if (!this->initialized_) {
    this->ble_->get_mac_msb_first(this->serial_.data());
    if (this->serial_ == std::array<uint8_t, 6>{})
      return;
    // A deterministic static-random address, used for both setup and press advertisements.
    this->serial_[0] |= 0xc0;
    if ((this->state_.paired || this->state_.pending) && this->state_.serial != this->serial_) {
      this->fail_("Stored pairing belongs to a different BLE identity", -1);
      return;
    }
    this->state_.serial = this->serial_;
    std::snprintf(this->name_, sizeof(this->name_), "OB%1X%02X-07",
                  this->serial_[3] & 15, this->serial_[4]);
    esp_err_t error = esp_ble_gap_set_device_name(this->name_);
    if (error == ESP_OK)
      error = esp_ble_gap_set_rand_addr(this->serial_.data());
    // Original ESP32 radio power is quantized in 3 dB steps; -3 is closest to Nordic -4.
    if (error == ESP_OK)
      error = esp_ble_tx_power_set(ESP_BLE_PWR_TYPE_ADV, ESP_PWR_LVL_N3);
    if (error != ESP_OK) {
      this->fail_("BLE identity setup", error);
      return;
    }
    this->setup_data_ = {0x02, 0x01, 0x06, 0x11, 0x07};
    std::copy(protocol::SERVICE_UUID.begin(), protocol::SERVICE_UUID.end(), this->setup_data_.begin() + 5);
    this->setup_data_[21] = 9;
    this->setup_data_[22] = 0x09;
    std::memcpy(this->setup_data_.data() + 23, this->name_, 8);
    this->initialized_ = true;
    this->create_service_();
    return;
  }
  if (!this->service_ready_) {
    if (this->service_requested_ && uint32_t(millis() - this->service_started_) > 10000)
      this->fail_("GATT service creation timed out", -1);
    return;
  }
  if (this->pairing_enabled_ && !this->pairing_open_()) {
    this->pairing_enabled_ = false;
    if (this->desired_ == Mode::PAIRING)
      this->desired_ = Mode::IDLE;
    this->status_(this->state_.paired ? "Paired; idle" : "Unpaired; pairing closed");
    ESP_LOGI(TAG, "pairing_closed");
    if (this->connection_ != 0xffff)
      esp_ble_gatts_close(this->server_->get_gatts_if(), this->connection_);
  }
  if (this->phase_ != Phase::IDLE && this->phase_ != Phase::ACTIVE &&
      uint32_t(millis() - this->transition_started_) > 5000) {
    this->fail_("Advertising transition timed out", -1);
    return;
  }
  this->update_radio_();
}

void SmartSlydrButton::update_radio_() {
  if (this->connection_ != 0xffff || this->reboot_pending_)
    return;
  if (this->phase_ == Phase::ACTIVE && this->current_ != this->desired_) {
    this->cancel_timeout("burst");
    this->phase_ = Phase::STOPPING;
    this->transition_started_ = millis();
    const esp_err_t error = esp_ble_gap_stop_advertising();
    if (error != ESP_OK)
      this->fail_("Advertising stop", error);
  } else if (this->phase_ == Phase::IDLE && this->desired_ != Mode::IDLE) {
    this->current_ = this->desired_;
    this->phase_ = Phase::CONFIGURING;
    this->transition_started_ = millis();
    auto *data = this->current_ == Mode::PAIRING ? this->setup_data_.data() : this->packet_.data();
    const size_t size = this->current_ == Mode::PAIRING ? this->setup_data_.size() : this->packet_.size();
    const esp_err_t error = esp_ble_gap_config_adv_data_raw(data, size);
    if (error != ESP_OK)
      this->fail_("Advertising payload configuration", error);
  }
}

void SmartSlydrButton::gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  if (this->is_failed() || param == nullptr)
    return;
  if (event == ESP_GAP_BLE_ADV_DATA_RAW_SET_COMPLETE_EVT && this->phase_ == Phase::CONFIGURING) {
    if (param->adv_data_raw_cmpl.status != ESP_BT_STATUS_SUCCESS) {
      this->fail_("Advertising payload", param->adv_data_raw_cmpl.status);
      return;
    }
    esp_ble_adv_params_t parameters{};
    parameters.adv_int_min = parameters.adv_int_max = 280;  // 175 ms in 0.625 ms units.
    parameters.adv_type = this->current_ == Mode::PAIRING ? ADV_TYPE_IND : ADV_TYPE_NONCONN_IND;
    parameters.own_addr_type = BLE_ADDR_TYPE_RANDOM;
    parameters.peer_addr_type = BLE_ADDR_TYPE_PUBLIC;
    parameters.channel_map = ADV_CHNL_ALL;
    parameters.adv_filter_policy = ADV_FILTER_ALLOW_SCAN_ANY_CON_ANY;
    this->phase_ = Phase::STARTING;
    this->transition_started_ = millis();
    const esp_err_t error = esp_ble_gap_start_advertising(&parameters);
    if (error != ESP_OK)
      this->fail_("Advertising start", error);
  } else if (event == ESP_GAP_BLE_ADV_START_COMPLETE_EVT && this->phase_ == Phase::STARTING) {
    if (param->adv_start_cmpl.status != ESP_BT_STATUS_SUCCESS) {
      this->fail_("Advertising start", param->adv_start_cmpl.status);
      return;
    }
    esp_bd_addr_t address{};
    uint8_t type = 0;
    const esp_err_t error = esp_ble_gap_get_local_used_addr(address, &type);
    if (error != ESP_OK || type != BLE_ADDR_TYPE_RANDOM ||
        std::memcmp(address, this->serial_.data(), 6) != 0) {
      this->fail_("Advertised identity does not match SERIAL", error);
      return;
    }
    this->phase_ = Phase::ACTIVE;
    if (this->current_ == Mode::PRESS || this->current_ == Mode::BOOT) {
      std::array<uint8_t, 32> digest{};
      mbedtls_sha256(this->packet_.data() + 7, 23, digest.data(), 0);
      char hash[65]{};
      for (size_t i = 0; i < digest.size(); i++)
        std::snprintf(hash + i * 2, 3, "%02x", digest[i]);
      if (this->current_ == Mode::PRESS) {
        ESP_LOGI(TAG, "button_press counter=%" PRIu32 " slot=%u nonce=%u sequence=%u manufacturer_sha256=%s",
                 this->press_counter_, this->state_.slot, this->state_.nonce, this->press_sequence_, hash);
        this->status_("Press transmitted; door response unknown");
      } else {
        ESP_LOGI(TAG, "boot_advertisement slot=%u manufacturer_sha256=%s", this->state_.slot, hash);
      }
      this->set_timeout("burst", this->burst_duration_, [this]() { this->desired_ = Mode::IDLE; });
    } else {
      ESP_LOGI(TAG, "pairing_advertising name=%s", this->name_);
    }
  } else if (event == ESP_GAP_BLE_ADV_STOP_COMPLETE_EVT && this->phase_ == Phase::STOPPING) {
    if (param->adv_stop_cmpl.status != ESP_BT_STATUS_SUCCESS) {
      this->fail_("Advertising stop", param->adv_stop_cmpl.status);
      return;
    }
    this->phase_ = Phase::IDLE;
    this->current_ = Mode::IDLE;
    if (this->desired_ == Mode::IDLE)
      ESP_LOGI(TAG, "advertising_idle");
  }
}

void SmartSlydrButton::handle_read_(esp_ble_gatts_cb_param_t *param) {
  const auto &request = param->read;
  const uint8_t zero = 0;
  const uint8_t *value = nullptr;
  size_t length = 0;
  if (request.handle == this->handles_[LED_VALUE]) {
    value = &this->state_.profile;
    length = 1;
  } else if (request.handle == this->handles_[CONFIG_VALUE]) {
    value = &zero;
    length = 1;
  } else if (request.handle == this->handles_[SERIAL_VALUE]) {
    value = this->serial_.data();
    length = this->serial_.size();
  } else {
    return;  // ESPHome's server owns its other services and responds to those requests.
  }
  esp_gatt_rsp_t response{};
  response.attr_value.handle = request.handle;
  response.attr_value.offset = request.offset;
  esp_gatt_status_t status = ESP_GATT_OK;
  if (request.offset > length) {
    status = ESP_GATT_INVALID_OFFSET;
  } else {
    response.attr_value.len = length - request.offset;
    std::memcpy(response.attr_value.value, value + request.offset, response.attr_value.len);
  }
  esp_ble_gatts_send_response(this->server_->get_gatts_if(), request.conn_id, request.trans_id,
                             status, &response);
  ESP_LOGD(TAG, "read field=%s length=%u", request.handle == this->handles_[SERIAL_VALUE] ? "SERIAL" :
             request.handle == this->handles_[LED_VALUE] ? "LED" : "Temp", response.attr_value.len);
}

void SmartSlydrButton::handle_write_(esp_ble_gatts_cb_param_t *param) {
  const auto &request = param->write;
  if (request.handle != this->handles_[LED_VALUE] && request.handle != this->handles_[CONFIG_VALUE])
    return;
  esp_gatt_status_t status = ESP_GATT_OK;
  auto next = this->state_;
  auto result = protocol::WriteResult::INVALID;
  const bool config = request.handle == this->handles_[CONFIG_VALUE];
  if (request.is_prep) {
    status = ESP_GATT_REQ_NOT_SUPPORTED;
  } else if (request.offset != 0) {
    status = ESP_GATT_INVALID_OFFSET;
  } else if (request.conn_id != this->connection_ ||
             (!this->pairing_open_() && !this->reboot_pending_) ||
             (this->has_provisioning_peer_ && this->peer_ != this->provisioning_peer_)) {
    status = ESP_GATT_WRITE_NOT_PERMIT;
  } else if (!config) {
    if (request.len != 1)
      status = ESP_GATT_INVALID_ATTR_LEN;
    else if (request.value[0] != 1 || this->reboot_pending_)
      status = ESP_GATT_REQ_NOT_SUPPORTED;
    else
      next.profile = 1;
  } else {
    result = protocol::provision(next, request.value, request.len);
    if (result == protocol::WriteResult::INVALID ||
        (this->reboot_pending_ && result != protocol::WriteResult::RETRY))
      status = ESP_GATT_REQ_NOT_SUPPORTED;
  }
  if (status == ESP_GATT_OK && result != protocol::WriteResult::RETRY) {
    if (!this->save_(next)) {
      status = ESP_GATT_ERROR;
    } else {
      this->has_provisioning_peer_ = true;
      this->provisioning_peer_ = this->peer_;
    }
  }
  // A successful final ATT response means credentials were committed to flash.
  if (request.need_rsp)
    esp_ble_gatts_send_response(this->server_->get_gatts_if(), request.conn_id, request.trans_id,
                               status, nullptr);
  ESP_LOGI(TAG, "write field=%s length=%u att_status=%u", config ? "Temp" : "LED", request.len, status);
  if (status == ESP_GATT_OK && result == protocol::WriteResult::COMPLETE) {
    this->reboot_pending_ = true;
    this->pairing_enabled_ = false;
    this->desired_ = Mode::IDLE;
    this->status_("Pairing saved; restarting");
    ESP_LOGI(TAG, "pairing_saved slot=%u nonce=%u; restarting in 2 seconds", next.slot, next.nonce);
    this->set_timeout("pairing_reset", 2000, []() { App.safe_reboot(); });
  }
}

void SmartSlydrButton::gatts_event_handler(esp_gatts_cb_event_t event, esp_gatt_if_t interface,
                                          esp_ble_gatts_cb_param_t *param) {
  if (this->is_failed() || interface != this->server_->get_gatts_if())
    return;
  switch (event) {
    case ESP_GATTS_CREATE_EVT:
      if (param->create.service_id.id.inst_id != 0x53 ||
          param->create.service_id.id.uuid.len != ESP_UUID_LEN_128 ||
          std::memcmp(param->create.service_id.id.uuid.uuid.uuid128,
                      protocol::SERVICE_UUID.data(), 16) != 0)
        break;
      if (param->create.status != ESP_GATT_OK) {
        this->fail_("GATT service creation", param->create.status);
        break;
      }
      this->handles_[0] = param->create.service_handle;
      this->characteristic_index_ = 0;
      this->add_characteristic_();
      break;
    case ESP_GATTS_ADD_CHAR_EVT:
      if (param->add_char.service_handle != this->handles_[0])
        break;
      if (param->add_char.status != ESP_GATT_OK || this->characteristic_index_ >= 3) {
        this->fail_("GATT characteristic creation", param->add_char.status);
        break;
      }
      this->handles_[2 + 3 * this->characteristic_index_] = param->add_char.attr_handle;
      this->add_description_();
      break;
    case ESP_GATTS_ADD_CHAR_DESCR_EVT:
      if (param->add_char_descr.service_handle != this->handles_[0])
        break;
      if (param->add_char_descr.status != ESP_GATT_OK || this->characteristic_index_ >= 3) {
        this->fail_("GATT description creation", param->add_char_descr.status);
        break;
      }
      this->handles_[3 + 3 * this->characteristic_index_] = param->add_char_descr.attr_handle;
      if (++this->characteristic_index_ < 3) {
        this->add_characteristic_();
      } else if (const esp_err_t error = esp_ble_gatts_start_service(this->handles_[0]); error != ESP_OK) {
        this->fail_("GATT service start", error);
      }
      break;
    case ESP_GATTS_START_EVT:
      if (param->start.service_handle != this->handles_[0])
        break;
      if (param->start.status != ESP_GATT_OK) {
        this->fail_("GATT service start", param->start.status);
        break;
      }
      this->service_ready_ = true;
      ESP_LOGI(TAG, "ready name=%s serial=%02X%02X%02X%02X%02X%02X paired=%s slot=%u",
               this->name_, this->serial_[0], this->serial_[1], this->serial_[2], this->serial_[3],
               this->serial_[4], this->serial_[5], this->state_.paired ? "true" : "false", this->state_.slot);
      if (!this->state_.paired || this->state_.pending) {
        this->pairing_enabled_ = true;
        this->pairing_started_ = millis();
        this->desired_ = Mode::PAIRING;
        this->status_("Pairing open");
      } else {
        this->packet_ = protocol::boot_packet(this->state_.slot, this->battery_);
        this->desired_ = Mode::BOOT;
        this->status_("Paired; idle");
      }
      break;
    case ESP_GATTS_CONNECT_EVT:
      if (!this->pairing_open_() || this->connection_ != 0xffff) {
        esp_ble_gatts_close(interface, param->connect.conn_id);
        break;
      }
      this->connection_ = param->connect.conn_id;
      std::copy_n(param->connect.remote_bda, 6, this->peer_.begin());
      // Connectable legacy advertising stops automatically on connection.
      this->phase_ = Phase::IDLE;
      this->current_ = Mode::IDLE;
      ESP_LOGI(TAG, "phone_connected");
      break;
    case ESP_GATTS_DISCONNECT_EVT:
      if (this->connection_ == param->disconnect.conn_id) {
        this->connection_ = 0xffff;
        ESP_LOGI(TAG, "phone_disconnected");
      }
      break;
    case ESP_GATTS_READ_EVT:
      this->handle_read_(param);
      break;
    case ESP_GATTS_WRITE_EVT:
      this->handle_write_(param);
      break;
    default:
      break;
  }
}

void SmartSlydrButton::ble_before_disabled_event_handler() {
  this->cancel_timeout("burst");
  this->initialized_ = this->service_requested_ = this->service_ready_ = false;
  this->connection_ = 0xffff;
  this->phase_ = Phase::IDLE;
  this->current_ = this->desired_ = Mode::IDLE;
  this->handles_.fill(0);
}

void SmartSlydrButton::dump_config() {
  ESP_LOGCONFIG(TAG, "SmartSlydr OneButton, protocol OB_7");
  ESP_LOGCONFIG(TAG, "  Advertising interval: 175 ms; burst: %" PRIu32 " ms", this->burst_duration_);
  ESP_LOGCONFIG(TAG, "  Original ESP32: timed burst, -3 dBm (Nordic firmware uses 5 events, -4 dBm)");
}

}  // namespace esphome::smartslydr_button
