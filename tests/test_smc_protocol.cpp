// REQ-04: SMC message layout and decoding.
#include "../native/smc_protocol.h"
#include <cstddef>
#include <cstdio>
#define CHECK(x) do { if (!(x)) { std::printf("FAIL line %d: %s\n", __LINE__, #x); return 1; } } while (0)
int main() {
    using namespace smc;
    CHECK(offsetof(Message, info) == 28);
    CHECK(offsetof(Message, result) == 40);
    CHECK(offsetof(Message, index) == 44);
    CHECK(offsetof(Message, bytes) == 48);
    CHECK(key_name(key_from("PSTR")) == "PSTR");
    CHECK(key_from("PSTR") == 0x50535452u);
    KeyInfo f{4, kFloatType, 0};
    const uint8_t le[] = {0x00, 0x00, 0x48, 0x42};  // 50.0f little-endian
    CHECK(decode_float(f, le) && *decode_float(f, le) == 50.0f);
    CHECK(!decode_float(KeyInfo{2, fourcc('s', 'p', '7', '8'), 0}, le));
    const uint8_t be[] = {0, 0, 1, 2};
    CHECK(decode_u32_be(be) == 258);
    CHECK(!plausible_celsius(0) && !plausible_celsius(-40) && !plausible_celsius(500));
    CHECK(plausible_celsius(35) && plausible_celsius(105));
    std::printf("smc protocol: ok\n");
}
