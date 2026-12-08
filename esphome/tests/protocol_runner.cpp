#include "protocol.h"
#include <openssl/hmac.h>
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <string>

using namespace esphome::smartslydr_button::protocol;

static bool sha1(const uint8_t *key, size_t key_size, const uint8_t *message,
                  size_t message_size, uint8_t *digest) {
  unsigned length = 0;
  return HMAC(EVP_sha1(), key, int(key_size), message, message_size, digest, &length) != nullptr && length == 20;
}

static void selftest() {
  State state{};
  assert(enrollment_nonce(35) == 17);
  assert(enrollment_nonce(0) == 0xba);
  assert(enrollment_nonce(0xf10) == 15);
  const uint8_t slot[]{3, 1, 5};
  const uint8_t key[]{2, 10, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9};
  const uint8_t seed[]{1, 4, 35, 0, 0, 0};
  Packet packet{};
  assert(!press_packet(state, 100, sha1, packet));
  assert(provision(state, seed, sizeof(seed)) == WriteResult::INVALID);
  assert(provision(state, slot, sizeof(slot)) == WriteResult::PARTIAL);
  assert(provision(state, seed, sizeof(seed)) == WriteResult::INVALID);
  assert(provision(state, key, sizeof(key)) == WriteResult::PARTIAL);
  assert(provision(state, seed, sizeof(seed)) == WriteResult::COMPLETE);
  assert(state.slot == 5 && state.nonce == 17 && state.counter == 1 && state.sequence == 0);
  assert(press_packet(state, 100, sha1, packet));
  assert(packet[9] == 5 && packet[21] == 5 && packet[24] == 17);
  advance(state);
  assert(state.counter == 2 && state.sequence == 1);
  assert(provision(state, seed, sizeof(seed)) == WriteResult::RETRY);
  assert(state.counter == 2);
  // Repeating a whole pairing transaction must not reuse an already-sent counter.
  assert(provision(state, slot, sizeof(slot)) == WriteResult::PARTIAL);
  assert(!press_packet(state, 100, sha1, packet));
  assert(provision(state, key, sizeof(key)) == WriteResult::PARTIAL);
  assert(provision(state, seed, sizeof(seed)) == WriteResult::COMPLETE);
  assert(state.counter == 2 && state.sequence == 1);
  // A different seed is a new credential generation, with its own counter and nonce.
  assert(provision(state, slot, sizeof(slot)) == WriteResult::PARTIAL);
  assert(provision(state, key, sizeof(key)) == WriteResult::PARTIAL);
  const uint8_t other_seed[]{1, 4, 0, 0, 0, 0};
  assert(provision(state, other_seed, sizeof(other_seed)) == WriteResult::COMPLETE);
  assert(state.counter == 1 && state.sequence == 0 && state.nonce == 0xba);
  state.sequence = 255;
  advance(state);
  assert(state.sequence == 0);
  State restored{};
  std::memcpy(&restored, &state, sizeof(State));
  assert(restored.counter == state.counter && restored.secret == state.secret);
  state.counter = UINT32_MAX;
  assert(!press_packet(state, 100, sha1, packet));
  const uint8_t malformed[]{2, 10, 1};
  assert(provision(state, malformed, sizeof(malformed)) == WriteResult::INVALID);
  assert(provision(state, nullptr, 0) == WriteResult::INVALID);
  assert(boot_packet(5, 100)[24] == 0xf0);
}

int main(int argc, char **argv) {
  if (argc == 1) {
    selftest();
    std::puts("State and provisioning checks passed");
    return 0;
  }
  if (argc != 8)
    return 2;
  State state{};
  const std::string key(argv[1]);
  if (key.size() != 20)
    return 2;
  for (size_t i = 0; i < 10; i++)
    state.secret[i] = uint8_t(std::stoul(key.substr(i * 2, 2), nullptr, 16));
  state.counter = uint32_t(std::stoul(argv[2]));
  state.slot = uint8_t(std::stoul(argv[3]));
  state.nonce = uint8_t(std::stoul(argv[4]));
  state.sequence = uint8_t(std::stoul(argv[5]));
  state.paired = 1;
  Packet packet{};
  if (std::string(argv[7]) == "boot")
    packet = boot_packet(state.slot, uint8_t(std::stoul(argv[6])));
  else if (!press_packet(state, uint8_t(std::stoul(argv[6])), sha1, packet))
    return 3;
  for (uint8_t byte : packet)
    std::printf("%02x", byte);
  std::puts("");
}
