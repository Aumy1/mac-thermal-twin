// AppleSMC user-client message layout and value decoding.
// Portable on purpose (no IOKit), so the layout can be unit-tested anywhere.
// The layout is undocumented by Apple; it matches the open-source tools that read the SMC.
#pragma once
#include <cstdint>
#include <cstring>
#include <optional>
#include <string>

namespace smc {

struct Version    { uint8_t major, minor, build, reserved; uint16_t release; };
struct PowerLimit { uint16_t version, length; uint32_t cpu, gpu, mem; };
struct KeyInfo    { uint32_t size, type; uint8_t attributes; };

struct Message {
    uint32_t   key;
    Version    version;
    PowerLimit limit;
    KeyInfo    info;
    uint8_t    result, status, command;
    uint32_t   index;
    uint8_t    bytes[32];
};
static_assert(sizeof(Message) == 80, "the kernel rejects any other message size");

enum Command : uint8_t { kReadValue = 5, kKeyAtIndex = 8, kReadInfo = 9 };
constexpr uint32_t kSelector = 2;  // IOConnectCallStructMethod selector

constexpr uint32_t fourcc(char a, char b, char c, char d) {
    return (uint32_t(uint8_t(a)) << 24) | (uint32_t(uint8_t(b)) << 16) |
           (uint32_t(uint8_t(c)) << 8) | uint32_t(uint8_t(d));
}
inline uint32_t key_from(const std::string& s) { return fourcc(s[0], s[1], s[2], s[3]); }
inline std::string key_name(uint32_t k) {
    return {char(k >> 24), char(k >> 16), char(k >> 8), char(k)};
}
constexpr uint32_t kFloatType = fourcc('f', 'l', 't', ' ');

// Apple Silicon reports sensors as little-endian 32-bit floats.
inline std::optional<float> decode_float(const KeyInfo& info, const uint8_t* bytes) {
    if (info.type != kFloatType || info.size != 4) return std::nullopt;
    uint32_t raw = uint32_t(bytes[0]) | uint32_t(bytes[1]) << 8 |
                   uint32_t(bytes[2]) << 16 | uint32_t(bytes[3]) << 24;
    float v;
    std::memcpy(&v, &raw, sizeof v);
    return v;
}
// Key counts (#KEY) are big-endian.
inline uint32_t decode_u32_be(const uint8_t* b) {
    return uint32_t(b[0]) << 24 | uint32_t(b[1]) << 16 | uint32_t(b[2]) << 8 | b[3];
}

// Power-gated cores report 0 or nonsense. Drop those instead of averaging them in.
inline bool plausible_celsius(double t) { return t > 1.0 && t < 130.0; }

}  // namespace smc
