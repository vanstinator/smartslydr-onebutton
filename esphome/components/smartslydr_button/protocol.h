#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>

namespace esphome::smartslydr_button::protocol {

using Packet = std::array<uint8_t, 30>;
using Hmac = bool (*)(const uint8_t *, size_t, const uint8_t *, size_t, uint8_t *);

inline constexpr std::array<uint8_t, 23> TEMPLATE{
    0x02, 0x15, 0x01, 0x12, 0x23, 0x34, 0x45, 0x56, 0x67, 0x78, 0x89, 0x9a,
    0xab, 0xbc, 0xcd, 0xde, 0xef, 0xf0, 0x33, 0x02, 0x03, 0x04, 0xc3};
inline constexpr std::array<uint8_t, 16> SERVICE_UUID{
    0x79, 0x3d, 0x64, 0x9e, 0x3f, 0xef, 0x1a, 0x0c,
    0x91, 0xba, 0x20, 0xcc, 0x00, 0xc0, 0xc1, 0xa5};
inline constexpr uint32_t STATE_MAGIC = 0x4f420001;

inline uint32_t read_le32(const uint8_t *p) {
  return uint32_t(p[0]) | uint32_t(p[1]) << 8 | uint32_t(p[2]) << 16 | uint32_t(p[3]) << 24;
}
inline void write_le32(uint8_t *p, uint32_t value) {
  for (size_t i = 0; i < 4; i++)
    p[i] = uint8_t(value >> (8 * i));
}
inline uint8_t enrollment_nonce(uint32_t seed) {
  uint8_t initial = uint8_t(seed >> 4);
  if (initial == 0)
    initial = 0xab;
  uint8_t result = uint8_t(initial + 15);
  return result == 0 ? 15 : result;
}

// One blob commits the credentials, pending transaction, and next counter together.
// Keep the format stable across OTA updates. No platform-dependent bool or pointer fields.
struct State {
  uint32_t magic{STATE_MAGIC};
  uint32_t seed{0};
  uint32_t counter{1};
  std::array<uint8_t, 10> secret{};
  std::array<uint8_t, 6> serial{};
  std::array<uint8_t, 10> pending_secret{};
  uint8_t slot{0};
  uint8_t nonce{0};
  uint8_t sequence{0};
  uint8_t profile{1};
  uint8_t paired{0};
  uint8_t pending{0};
  uint8_t pending_slot{0};
  uint8_t pending_has_secret{0};
};
static_assert(sizeof(State) == 48);

enum class WriteResult { INVALID, PARTIAL, COMPLETE, RETRY };

inline WriteResult provision(State &state, const uint8_t *value, size_t length) {
  if (length < 2)
    return WriteResult::INVALID;
  const uint8_t op = value[0];
  const size_t size = op == 1 ? 4 : op == 2 ? 10 : op == 3 ? 1 : 0;
  if (size == 0 || value[1] != size || length != size + 2)
    return WriteResult::INVALID;
  const auto *payload = value + 2;
  if (op == 3) {
    state.pending = 1;
    state.pending_slot = payload[0];
    state.pending_has_secret = 0;
    state.pending_secret.fill(0);
    return WriteResult::PARTIAL;
  }
  if (!state.pending) {
    if (state.paired && ((op == 1 && read_le32(payload) == state.seed) ||
                         (op == 2 && std::memcmp(payload, state.secret.data(), 10) == 0)))
      return WriteResult::RETRY;
    return WriteResult::INVALID;
  }
  if (op == 2) {
    std::memcpy(state.pending_secret.data(), payload, 10);
    state.pending_has_secret = 1;
    return WriteResult::PARTIAL;
  }
  if (!state.pending_has_secret)
    return WriteResult::INVALID;
  const uint32_t seed = read_le32(payload);
  const bool identical = state.paired && state.seed == seed && state.slot == state.pending_slot &&
                         state.secret == state.pending_secret;
  if (!identical) {
    state.secret = state.pending_secret;
    state.slot = state.pending_slot;
    state.seed = seed;
    state.nonce = enrollment_nonce(seed);
    state.counter = 1;
    state.sequence = 0;
  }
  state.paired = 1;
  state.pending = state.pending_has_secret = state.pending_slot = 0;
  state.pending_secret.fill(0);
  return WriteResult::COMPLETE;
}

inline Packet boot_packet(uint8_t slot, uint8_t battery) {
  Packet out{0x02, 0x01, 0x06, 0x1a, 0xff, 0x59, 0x00};
  std::memcpy(out.data() + 7, TEMPLATE.data(), TEMPLATE.size());
  out[9] = slot;
  out[10] = battery;
  out[22] = 0;
  return out;
}

inline bool press_packet(const State &state, uint8_t battery, Hmac hmac, Packet &out) {
  if (!state.paired || state.pending || battery > 100 || state.counter == UINT32_MAX)
    return false;
  std::array<uint8_t, 16> key{};
  std::memcpy(key.data(), state.secret.data(), 10);
  write_le32(key.data() + 10, state.counter);
  key[14] = state.slot;
  key[15] = state.nonce;
  std::array<uint8_t, 8> message{};
  for (size_t i = 0; i < 4; i++)
    message[7 - i] = uint8_t(state.counter >> (8 * i));
  std::array<uint8_t, 20> digest{};
  const bool ok = hmac(key.data(), key.size(), message.data(), message.size(), digest.data());
  // Volatile stores prevent optimization from retaining the derived key on the stack.
  volatile uint8_t *wipe = key.data();
  for (size_t i = 0; i < key.size(); i++)
    wipe[i] = 0;
  if (!ok)
    return false;
  const uint8_t offset = digest[19] & 15;
  const uint32_t truncated = (uint32_t(digest[offset] & 0x7f) << 24) |
                             (uint32_t(digest[offset + 1]) << 16) |
                             (uint32_t(digest[offset + 2]) << 8) | digest[offset + 3];
  out = boot_packet(state.slot, battery);
  write_le32(out.data() + 11, truncated % 1000000);
  out[15] = state.sequence;
  out[16] = 6;
  write_le32(out.data() + 17, state.counter);
  out[21] = state.slot;
  out[24] = state.nonce;
  return true;
}

inline void advance(State &state) {
  state.counter++;
  state.sequence++;
}

}  // namespace esphome::smartslydr_button::protocol
