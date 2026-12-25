// cpu_stress: repeatable CPU heat source.
//   cpu_stress --seconds 60 [--threads N] [--duty 1.0]
// Each thread runs fused multiply-adds on vectors that stay in registers, so the load does
// not depend on cache or memory. --duty 0.5 = busy half of every 100 ms.
// It always stops by itself: at the deadline, on Ctrl-C/SIGTERM, or if its parent dies.
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>
#include <vector>
#ifdef __APPLE__
#include <pthread/qos.h>
#endif

namespace {
std::atomic<bool> g_stop{false};
static_assert(std::atomic<bool>::is_always_lock_free, "needed in a signal handler");
void on_signal(int) { g_stop = true; }

using Clock = std::chrono::steady_clock;
typedef float Vec __attribute__((vector_size(16)));
constexpr int kLanes = 16, kIters = 4096;

float burn_block(float seed) {
    Vec v[kLanes];
    for (int i = 0; i < kLanes; ++i) v[i] = Vec{seed, seed + 1, seed + 2, seed + 3} + float(i);
    const Vec a = {0.999f, 0.998f, 0.997f, 0.996f}, b = {0.01f, 0.02f, 0.03f, 0.04f};
    for (int n = 0; n < kIters; ++n)
        for (int i = 0; i < kLanes; ++i) v[i] = v[i] * a + b;  // stays bounded
    Vec s = v[0];
    for (int i = 1; i < kLanes; ++i) s += v[i];
    return s[0] + s[1] + s[2] + s[3];
}

void worker(double duty, Clock::time_point deadline, std::atomic<uint64_t>& blocks) {
#ifdef __APPLE__
    pthread_set_qos_class_self_np(QOS_CLASS_USER_INITIATED, 0);  // allow performance cores
#endif
    const auto period = std::chrono::milliseconds(100);
    const auto busy = std::chrono::duration_cast<Clock::duration>(period * duty);
    volatile float sink = 1.0f;
    uint64_t n = 0;
    auto start = Clock::now();
    while (!g_stop && start < deadline) {
        do { sink = burn_block(sink * 1e-3f); ++n; }
        while (!g_stop && Clock::now() - start < busy);
        if (duty < 1.0) std::this_thread::sleep_until(start + period);
        start = Clock::now();
    }
    blocks += n;
}
}  // namespace

int main(int argc, char** argv) {
    double seconds = 0, duty = 1.0;
    int threads = int(std::thread::hardware_concurrency());
    for (int i = 1; i < argc; i += 2) {
        std::string a = argv[i];
        if (i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); return 2; }
        if (a == "--seconds") seconds = std::atof(argv[i + 1]);
        else if (a == "--threads") threads = std::atoi(argv[i + 1]);
        else if (a == "--duty") duty = std::atof(argv[i + 1]);
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
    }
    if (!(seconds > 0 && seconds <= 7200) || threads < 1 || threads > 256 || !(duty > 0 && duty <= 1)) {
        std::fprintf(stderr, "usage: cpu_stress --seconds (0,7200] [--threads N] [--duty (0,1]]\n");
        return 2;
    }
    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);
    const pid_t parent = getppid();
    const auto t0 = Clock::now();
    const auto deadline = t0 + std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(seconds));
    std::atomic<uint64_t> blocks{0};
    std::vector<std::thread> pool;
    for (int i = 0; i < threads; ++i) pool.emplace_back(worker, duty, deadline, std::ref(blocks));
    while (!g_stop && Clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        if (getppid() != parent) g_stop = true;
    }
    g_stop = true;
    for (auto& t : pool) t.join();
    const double dt = std::chrono::duration<double>(Clock::now() - t0).count();
    // Compare gflops between runs: a drop at equal settings means throttling.
    const double flops = double(blocks.load()) * kIters * kLanes * 4 * 2;
    std::printf("{\"threads\":%d,\"duty\":%.2f,\"seconds\":%.2f,\"gflops\":%.2f}\n",
                threads, duty, dt, flops / dt / 1e9);
}
