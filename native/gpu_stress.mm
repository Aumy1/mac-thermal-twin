// gpu_stress: repeatable GPU heat source using a Metal compute shader.
//   gpu_stress --seconds 60 [--duty 1.0]
// Work is sent in short batches, so the display stays responsive and a stop is quick.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>

static std::atomic<bool> g_stop{false};
static void on_signal(int) { g_stop = true; }

static NSString* const kShader = @R"(
#include <metal_stdlib>
using namespace metal;
kernel void burn(device float4* out [[buffer(0)]], constant uint& iters [[buffer(1)]],
                 uint id [[thread_position_in_grid]]) {
    float4 v = float4(id & 255u) * 0.01f + float4(1, 2, 3, 4);
    float4 w = v.wzyx;
    for (uint i = 0; i < iters; ++i) {
        v = fma(v, float4(0.999f), w * 0.0001f);
        w = fma(w, float4(0.998f), v * 0.0001f);
    }
    out[id] = v + w;
})";

int main(int argc, char** argv) {
    @autoreleasepool {
        double seconds = 0, duty = 1.0;
        for (int i = 1; i < argc; i += 2) {
            std::string a = argv[i];
            if (i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); return 2; }
            if (a == "--seconds") seconds = std::atof(argv[i + 1]);
            else if (a == "--duty") duty = std::atof(argv[i + 1]);
            else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
        }
        if (!(seconds > 0 && seconds <= 7200) || !(duty > 0 && duty <= 1)) {
            std::fprintf(stderr, "usage: gpu_stress --seconds (0,7200] [--duty (0,1]]\n");
            return 2;
        }
        std::signal(SIGINT, on_signal);
        std::signal(SIGTERM, on_signal);

        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        if (!device) { std::fprintf(stderr, "no Metal GPU\n"); return 1; }
        NSError* error = nil;
        id<MTLLibrary> lib = [device newLibraryWithSource:kShader options:nil error:&error];
        id<MTLFunction> fn = [lib newFunctionWithName:@"burn"];
        id<MTLComputePipelineState> pipe =
            fn ? [device newComputePipelineStateWithFunction:fn error:&error] : nil;
        if (!pipe) {
            std::fprintf(stderr, "shader error: %s\n", error.localizedDescription.UTF8String);
            return 1;
        }
        const NSUInteger width = 1 << 18;
        id<MTLBuffer> buf = [device newBufferWithLength:width * 16 options:MTLResourceStorageModePrivate];
        id<MTLCommandQueue> queue = [device newCommandQueue];
        if (!buf || !queue) { std::fprintf(stderr, "Metal allocation failed\n"); return 1; }

        using Clock = std::chrono::steady_clock;
        const pid_t parent = getppid();
        const auto t0 = Clock::now();
        const auto secs = [](Clock::duration d) { return std::chrono::duration<double>(d).count(); };
        double iterations = 0;
        uint32_t iters = 256;  // tuned below to about 20 ms per batch
        while (!g_stop && secs(Clock::now() - t0) < seconds && getppid() == parent) {
            @autoreleasepool {
                const auto b0 = Clock::now();
                id<MTLCommandBuffer> cmd = [queue commandBuffer];
                id<MTLComputeCommandEncoder> enc = [cmd computeCommandEncoder];
                [enc setComputePipelineState:pipe];
                [enc setBuffer:buf offset:0 atIndex:0];
                [enc setBytes:&iters length:sizeof iters atIndex:1];
                [enc dispatchThreads:MTLSizeMake(width, 1, 1)
                    threadsPerThreadgroup:MTLSizeMake(pipe.maxTotalThreadsPerThreadgroup, 1, 1)];
                [enc endEncoding];
                [cmd commit];
                [cmd waitUntilCompleted];
                if (cmd.status == MTLCommandBufferStatusError) {
                    std::fprintf(stderr, "GPU error: %s\n", cmd.error.localizedDescription.UTF8String);
                    return 1;
                }
                iterations += double(iters) * width;
                const double busy = secs(Clock::now() - b0);
                if (duty < 1.0)
                    std::this_thread::sleep_for(std::chrono::duration<double>(busy * (1 - duty) / duty));
                iters = uint32_t(std::clamp(iters * 0.020 / std::max(busy, 1e-4), 64.0, 1048576.0));
            }
        }
        const double dt = secs(Clock::now() - t0);
        std::printf("{\"duty\":%.2f,\"seconds\":%.2f,\"giga_iterations_per_s\":%.3f}\n",
                    duty, dt, iterations / dt / 1e9);
    }
    return 0;
}
