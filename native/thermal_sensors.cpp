// thermal_sensors: prints one JSON object per line with every temperature sensor
// (IOHID + AppleSMC) and total system power. Read-only. No sudo.
//   thermal_sensors [--interval-ms 1000] [--count 0]      (count 0 = until killed)
#include "smc_protocol.h"

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <mach/mach_time.h>
#include <unistd.h>

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <map>
#include <string>
#include <thread>
#include <vector>

// Private IOKit HID calls: exported by IOKit, but absent from the public headers.
extern "C" {
typedef struct __IOHIDEventSystemClient* HIDClient;
typedef struct __IOHIDServiceClient* HIDService;
typedef struct __IOHIDEvent* HIDEvent;
HIDClient  IOHIDEventSystemClientCreate(CFAllocatorRef);
int        IOHIDEventSystemClientSetMatching(HIDClient, CFDictionaryRef);
CFArrayRef IOHIDEventSystemClientCopyServices(HIDClient);
CFTypeRef  IOHIDServiceClientCopyProperty(HIDService, CFStringRef);
HIDEvent   IOHIDServiceClientCopyEvent(HIDService, int64_t type, int32_t, int64_t);
double     IOHIDEventGetFloatValue(HIDEvent, int32_t field);
}

namespace {
constexpr int64_t kTemperatureEvent = 15;

std::string to_string(CFTypeRef ref) {
    char buf[256] = {0};
    if (ref && CFGetTypeID(ref) == CFStringGetTypeID())
        CFStringGetCString((CFStringRef)ref, buf, sizeof buf, kCFStringEncodingUTF8);
    return buf;
}

class HidSensors {
public:
    HidSensors() {
        int page = 0xff00, usage = 0x0005;  // Apple vendor page, temperature sensor
        CFStringRef keys[] = {CFSTR("PrimaryUsagePage"), CFSTR("PrimaryUsage")};
        CFNumberRef nums[] = {CFNumberCreate(nullptr, kCFNumberIntType, &page),
                              CFNumberCreate(nullptr, kCFNumberIntType, &usage)};
        CFDictionaryRef match = CFDictionaryCreate(
            nullptr, (const void**)keys, (const void**)nums, 2,
            &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
        client_ = IOHIDEventSystemClientCreate(kCFAllocatorDefault);
        if (client_) {
            IOHIDEventSystemClientSetMatching(client_, match);
            services_ = IOHIDEventSystemClientCopyServices(client_);
        }
        CFRelease(match); CFRelease(nums[0]); CFRelease(nums[1]);
        if (!services_) return;
        std::map<std::string, int> seen;  // some names repeat: "x", "x#2", ...
        for (CFIndex i = 0; i < CFArrayGetCount(services_); ++i) {
            auto svc = (HIDService)CFArrayGetValueAtIndex(services_, i);
            CFTypeRef prop = IOHIDServiceClientCopyProperty(svc, CFSTR("Product"));
            std::string name = to_string(prop);
            if (prop) CFRelease(prop);
            if (name.empty()) continue;
            int n = ++seen[name];
            if (n > 1) name += "#" + std::to_string(n);
            sensors_.push_back({name, svc});
        }
    }
    std::vector<std::pair<std::string, double>> read() const {
        std::vector<std::pair<std::string, double>> out;
        for (auto& [name, svc] : sensors_) {
            HIDEvent ev = IOHIDServiceClientCopyEvent(svc, kTemperatureEvent, 0, 0);
            if (!ev) continue;
            double t = IOHIDEventGetFloatValue(ev, int32_t(kTemperatureEvent << 16));
            CFRelease((CFTypeRef)ev);
            if (smc::plausible_celsius(t)) out.push_back({name, t});
        }
        return out;
    }
private:
    HIDClient client_ = nullptr;
    CFArrayRef services_ = nullptr;
    std::vector<std::pair<std::string, HIDService>> sensors_;
};

class Smc {
public:
    Smc() {
        io_iterator_t it = 0;
        if (IOServiceGetMatchingServices(MACH_PORT_NULL, IOServiceMatching("AppleSMC"), &it)) return;
        while (io_object_t dev = IOIteratorNext(it)) {
            io_name_t name = {0};
            IORegistryEntryGetName(dev, name);
            if (!conn_ && std::string(name) == "AppleSMCKeysEndpoint" &&
                IOServiceOpen(dev, mach_task_self(), 0, &conn_) != KERN_SUCCESS) conn_ = 0;
            IOObjectRelease(dev);
        }
        IOObjectRelease(it);
        if (conn_) discover();
    }
    ~Smc() { if (conn_) IOServiceClose(conn_); }

    std::vector<std::pair<std::string, double>> temperatures() const {
        std::vector<std::pair<std::string, double>> out;
        for (auto& [key, info] : temps_)
            if (auto v = value(key, info); v && smc::plausible_celsius(*v))
                out.push_back({smc::key_name(key), *v});
        return out;
    }
    // PSTR: total system power in watts.
    std::optional<float> system_watts() const {
        if (!has_pstr_) return std::nullopt;
        return value(smc::key_from("PSTR"), pstr_);
    }
private:
    bool call(smc::Message& in, smc::Message& out) const {
        size_t n = sizeof out;
        return IOConnectCallStructMethod(conn_, smc::kSelector, &in, sizeof in, &out, &n) ==
                   KERN_SUCCESS && out.result == 0;
    }
    std::optional<smc::KeyInfo> info(uint32_t key) const {
        smc::Message in{}, out{};
        in.key = key; in.command = smc::kReadInfo;
        if (!call(in, out)) return std::nullopt;
        return out.info;
    }
    std::optional<float> value(uint32_t key, const smc::KeyInfo& ki) const {
        smc::Message in{}, out{};
        in.key = key; in.info = ki; in.command = smc::kReadValue;
        if (!call(in, out)) return std::nullopt;
        return smc::decode_float(ki, out.bytes);
    }
    void discover() {
        if (auto p = info(smc::key_from("PSTR"))) { pstr_ = *p; has_pstr_ = true; }
        auto ci = info(smc::key_from("#KEY"));
        if (!ci) return;
        smc::Message in{}, out{};
        in.key = smc::key_from("#KEY"); in.info = *ci; in.command = smc::kReadValue;
        if (!call(in, out)) return;
        uint32_t count = smc::decode_u32_be(out.bytes);
        for (uint32_t i = 0; i < count && i < 20000; ++i) {
            smc::Message q{}, r{};
            q.command = smc::kKeyAtIndex; q.index = i;
            if (!call(q, r) || (r.key >> 24) != 'T') continue;  // T*** = temperatures
            auto ki = info(r.key);
            if (ki && ki->type == smc::kFloatType && ki->size == 4) temps_.push_back({r.key, *ki});
        }
    }
    io_connect_t conn_ = 0;
    std::vector<std::pair<uint32_t, smc::KeyInfo>> temps_;
    smc::KeyInfo pstr_{};
    bool has_pstr_ = false;
};

void print_map(const char* label, const std::vector<std::pair<std::string, double>>& values) {
    std::printf("\"%s\":{", label);
    bool first = true;
    for (auto& [name, v] : values) {
        std::printf(first ? "\"" : ",\"");
        for (unsigned char c : name) {
            if (c == '"' || c == '\\') std::printf("\\%c", c);
            else if (c < 0x20) std::printf("\\u%04x", c);
            else std::putchar(c);
        }
        std::printf("\":%.3f", v);
        first = false;
    }
    std::printf("}");
}
}  // namespace

int main(int argc, char** argv) {
    long interval_ms = 1000, count = 0;
    for (int i = 1; i + 1 < argc; i += 2) {
        std::string a = argv[i];
        if (a == "--interval-ms") interval_ms = std::atol(argv[i + 1]);
        else if (a == "--count") count = std::atol(argv[i + 1]);
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
    }
    if (interval_ms < 50) interval_ms = 50;

    HidSensors hid;
    Smc smc_client;
    const pid_t parent = getppid();
    auto next = std::chrono::steady_clock::now();
    for (long i = 0; count == 0 || i < count; ++i) {
        auto h = hid.read();
        auto s = smc_client.temperatures();
        if (i == 0 && h.empty() && s.empty()) {
            std::fprintf(stderr, "no temperature sensors are readable on this Mac\n");
            return 1;
        }
        std::printf("{");
        print_map("hid", h); std::printf(",");
        print_map("smc", s);
        auto w = smc_client.system_watts();
        if (w && std::isfinite(*w)) std::printf(",\"system_w\":%.4f}\n", *w);
        else std::printf(",\"system_w\":null}\n");
        if (std::fflush(stdout) != 0) return 0;      // reader went away
        if (getppid() != parent) return 0;           // logger crashed
        next += std::chrono::milliseconds(interval_ms);
        std::this_thread::sleep_until(next);
    }
}
