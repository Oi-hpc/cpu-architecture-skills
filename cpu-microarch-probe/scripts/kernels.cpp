#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <memory>
#include <numeric>
#include <random>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#ifdef __linux__
#include <linux/perf_event.h>
#include <sched.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <unistd.h>
#elif defined(_WIN32)
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#endif
#include "isa_kernels.hpp"
#include "forward_kernels.hpp"
#include "fma_kernels.hpp"

using Clock = std::chrono::steady_clock;
#if defined(__aarch64__) || defined(_M_ARM64)
constexpr const char *build_isa = "aarch64";
#elif defined(__x86_64__) || defined(_M_X64)
constexpr const char *build_isa = "x86_64";
#elif defined(__arm__) || defined(_M_ARM)
constexpr const char *build_isa = "arm";
#elif defined(__i386__) || defined(_M_IX86)
constexpr const char *build_isa = "x86";
#else
constexpr const char *build_isa = "other";
#endif

static int current_cpu()
{
#ifdef __linux__
    return sched_getcpu();
#elif defined(_WIN32)
    PROCESSOR_NUMBER p{};
    GetCurrentProcessorNumberEx(&p);
    return 64 * p.Group + p.Number;
#else
    return -1;
#endif
}

static bool pin(int cpu)
{
    if (cpu < 0) return true;
#ifdef __linux__
    const std::size_t size = CPU_ALLOC_SIZE(cpu + 1);
    cpu_set_t *set = CPU_ALLOC(cpu + 1);
    if (!set) return false;
    CPU_ZERO_S(size, set);
    CPU_SET_S(cpu, size, set);
    bool ok = sched_setaffinity(0, size, set) == 0;
    CPU_FREE(set);
    return ok && current_cpu() == cpu;
#elif defined(_WIN32)
    GROUP_AFFINITY mask{};
    unsigned bit = unsigned(cpu) % 64;
    if (bit >= 8 * sizeof(mask.Mask)) return false;
    mask.Group = static_cast<WORD>(cpu / 64);
    mask.Mask = KAFFINITY(1) << bit;
    return SetThreadGroupAffinity(GetCurrentThread(), &mask, nullptr) && current_cpu() == cpu;
#else
    return false;
#endif
}

// Counters cover this userspace thread. A failed group leaves the time measurement usable.
struct Measure {
    Clock::time_point start;
    int first_cpu = -1, last_cpu = -1, pmu_errno = 0;
    std::int64_t elapsed_ns = 0;
    std::uint64_t counts[7]{};  // nr, enabled, running, cycles, instructions, optional branches and misses
    unsigned group_size = 2;
    bool read_ok = false;
#ifdef __linux__
    int leader = -1, member = -1, branch_fd = -1, miss_fd = -1;
    static int event(unsigned config, int group)
    {
        perf_event_attr attr{};
        attr.size = sizeof(attr);
        attr.type = PERF_TYPE_HARDWARE;
        attr.config = config;
        attr.disabled = group < 0;
        attr.exclude_kernel = attr.exclude_hv = 1;
        attr.read_format = PERF_FORMAT_GROUP | PERF_FORMAT_TOTAL_TIME_ENABLED | PERF_FORMAT_TOTAL_TIME_RUNNING;
        return static_cast<int>(syscall(SYS_perf_event_open, &attr, 0, -1, group, 0));
    }
#endif
    explicit Measure(bool counters = true, bool branch_counts = false)
    {
#ifdef __linux__
        if (counters) {
            leader = event(PERF_COUNT_HW_CPU_CYCLES, -1);
            if (leader >= 0) member = event(PERF_COUNT_HW_INSTRUCTIONS, leader);
            if (member < 0) pmu_errno = errno;
            if (member >= 0 && branch_counts) {
                branch_fd = event(PERF_COUNT_HW_BRANCH_INSTRUCTIONS, leader);
                if (branch_fd >= 0) {
                    miss_fd = event(PERF_COUNT_HW_BRANCH_MISSES, leader);
                    if (miss_fd >= 0) group_size = 4;
                    else { close(branch_fd); branch_fd = -1; }
                }
            }
        }
#else
        (void)counters; (void)branch_counts;
#endif
    }
    ~Measure()
    {
#ifdef __linux__
        if (miss_fd >= 0) close(miss_fd);
        if (branch_fd >= 0) close(branch_fd);
        if (member >= 0) close(member);
        if (leader >= 0) close(leader);
#endif
    }
    void begin()
    {
        first_cpu = current_cpu();
#ifdef __linux__
        if (member >= 0 && ioctl(leader, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP) < 0) pmu_errno = errno;
#endif
        start = Clock::now();
    }
    void end()
    {
        elapsed_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - start).count();
#ifdef __linux__
        if (member >= 0 && !pmu_errno) {
            const auto bytes = (3 + group_size) * sizeof(counts[0]);
            if (ioctl(leader, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP) == 0 &&
                read(leader, counts, bytes) == static_cast<ssize_t>(bytes))
                read_ok = counts[0] == group_size && counts[2] && counts[1] == counts[2];
            else pmu_errno = errno;
        }
#endif
        last_cpu = current_cpu();
    }
    void emit(std::uint64_t units, bool checked) const
    {
        if (!checked || elapsed_ns <= 0) throw std::runtime_error("workload or timer check failed");
        std::cout << "{\"compiled_isa\":\"" << build_isa << "\",\"elapsed_ns\":" << elapsed_ns << ",\"units\":" << units
                  << ",\"cpu_before\":" << first_cpu << ",\"cpu_after\":" << last_cpu
                  << ",\"cycles\":" << (read_ok ? std::to_string(counts[3]) : "null")
                  << ",\"instructions\":" << (read_ok ? std::to_string(counts[4]) : "null")
                  << ",\"branches\":" << (read_ok && group_size == 4 ? std::to_string(counts[5]) : "null")
                  << ",\"branch_misses\":" << (read_ok && group_size == 4 ? std::to_string(counts[6]) : "null")
                  << ",\"pmu_enabled_ns\":" << counts[1] << ",\"pmu_running_ns\":" << counts[2]
                  << ",\"pmu_errno\":" << pmu_errno << "}\n";
    }
};

struct Ring {
    std::vector<unsigned char> memory;
    Node *head, *expected;
    std::size_t count;
    Ring(std::size_t kib, std::size_t stride, unsigned seed, std::size_t steps)
    {
        if (!kib || kib > (std::numeric_limits<std::size_t>::max() - stride) / 1024 ||
            stride < sizeof(Node) || (stride & (stride - 1)) || kib * 1024 % stride)
            throw std::runtime_error("working set must contain a whole number of spaced nodes");
        count = kib * 1024 / stride;
        if (count < 2 || count > UINT32_MAX) throw std::runtime_error("unsupported ring length");
        memory.resize(kib * 1024 + stride);
        void *base = memory.data();
        std::size_t space = memory.size();
        if (!std::align(stride, kib * 1024, base, space)) throw std::runtime_error("alignment failed");
        auto node = [=](std::size_t i) {
            return reinterpret_cast<Node *>(static_cast<unsigned char *>(base) + stride * i);
        };
        std::vector<std::uint32_t> order(count);
        std::iota(order.begin(), order.end(), std::uint32_t(0));
        std::mt19937 rng(seed);
        // Explicit shuffle so the same seed gives the same ring on both ISAs.
        for (std::size_t i = count - 1; i; --i) std::swap(order[i], order[rng() % (i + 1)]);
        for (std::size_t i = 0; i < count; ++i)
            new (node(order[i])) Node{node(order[(i + 1) % count])};
        head = node(order[0]);
        expected = node(order[steps % count]);
    }
};

static Node *walk(Node *p, std::size_t n)
{
    while (n >= 8) {
        for (unsigned i = 0; i < 8; ++i) p = p->next;
        n -= 8;
    }
    while (n--) p = p->next;
    return p;
}

static void run_memory(const std::string &mode, std::size_t steps, unsigned seed,
                       std::size_t kib, std::size_t stride, unsigned gap, bool writes)
{
    Ring a(kib, stride, seed, steps);
    if (walk(a.head, a.count) != a.head) throw std::runtime_error("ring A failed warmup");
    Measure timer;
    if (mode == "cache") {
        timer.begin();
        Node *end = walk(a.head, steps);
        timer.end();
        timer.emit(steps, end == a.expected);
        return;
    }
#ifdef PROBE_GNU_ISA
    Ring b(kib, stride, seed ^ 0x9e3779b9u, steps);
    if (walk(b.head, b.count) != b.head) throw std::runtime_error("ring B failed warmup");
    auto kernel = select_window(gap, writes);
    kernel({a.head, b.head}, 16);
    timer.begin();
    Pair end = kernel({a.head, b.head}, steps);
    timer.end();
    timer.emit(steps, end.a == a.expected && end.b == b.expected);
#else
    (void)gap; (void)writes;
    throw std::runtime_error("window needs GCC or Clang with x86 or Arm GNU assembly");
#endif
}

static void run_branch(std::size_t steps, unsigned seed, bool shuffled)
{
#ifdef PROBE_GNU_ISA
    std::vector<unsigned char> pattern(4096);
    std::fill(pattern.begin() + 2048, pattern.end(), 1);
    if (shuffled) {
        std::mt19937 rng(seed);
        for (std::size_t i = pattern.size() - 1; i; --i) std::swap(pattern[i], pattern[rng() % (i + 1)]);
    }
    steps = (steps + 4095) / 4096 * 4096;
    if (branch_loop(pattern.data(), 4096) != 8192) throw std::runtime_error("branch warmup failed");
    Measure timer(true, true);
    timer.begin();
    auto sum = branch_loop(pattern.data(), steps);
    timer.end();
    timer.emit(steps, sum == std::uint32_t(2 * steps));
#else
    (void)steps; (void)seed; (void)shuffled;
    throw std::runtime_error("branch needs GCC or Clang with x86 or Arm GNU assembly");
#endif
}

static void run_handoff(std::size_t steps, int peer)
{
    alignas(128) std::atomic<unsigned> turn{0};
    alignas(128) std::atomic<int> ready{0};
    constexpr unsigned warm = 8192;
    int peer_after = -1;
    std::thread responder([&] {
        if (!pin(peer)) { ready.store(-1); return; }
        ready.store(1);
        for (std::size_t i = 0; i < steps + warm; ++i) {
            while (turn.load(std::memory_order_acquire) != 1) {}
            turn.store(0, std::memory_order_release);
        }
        peer_after = current_cpu();
    });
    while (!ready.load()) {}
    if (ready.load() < 0) { responder.join(); throw std::runtime_error("peer CPU pin failed"); }
    auto exchange = [&](std::size_t n) {
        while (n--) {
            turn.store(1, std::memory_order_release);
            while (turn.load(std::memory_order_acquire)) {}
        }
    };
    exchange(warm);
    Measure timer(false);
    timer.begin(); exchange(steps); timer.end();
    responder.join();
    if (peer_after != peer) throw std::runtime_error("handoff responder moved");
    timer.emit(2 * steps, turn.load() == 0);
}

static std::int64_t nanos(Clock::duration d)
{
    return std::chrono::duration_cast<std::chrono::nanoseconds>(d).count();
}

static void run_sharing(std::size_t steps, int peer, unsigned line, const std::string &layout)
{
    using Counter = std::atomic<std::uint64_t>;
    alignas(256) Counter counters[64]{};
    auto &a = counters[0];
    auto &b = counters[layout == "true" ? 0 : layout == "false" ? 1 : line / sizeof(Counter)];
    if (!a.is_lock_free() || sizeof(Counter) * 2 > line || line % sizeof(Counter))
        throw std::runtime_error("unsupported atomic layout");
    a.store(0); b.store(0);
    alignas(256) std::atomic<int> ready{0};
    alignas(256) std::atomic<bool> go{false};
    auto add = [](Counter &c, std::size_t n) {
        while (n--) c.fetch_add(1, std::memory_order_relaxed);
    };
    Clock::time_point peer_start, peer_end;
    int peer_after = -1;
    std::thread worker([&] {
        if (!pin(peer)) { ready.store(-1); return; }
        add(b, 1024);
        ready.store(1);
        while (!go.load(std::memory_order_acquire)) {}
        peer_start = Clock::now();
        add(b, steps);
        peer_end = Clock::now();
        peer_after = current_cpu();
    });
    add(a, 1024);
    while (!ready.load()) {}
    if (ready.load() < 0) { worker.join(); throw std::runtime_error("peer pin failed"); }
    int first = current_cpu();
    go.store(true, std::memory_order_release);
    auto start = Clock::now();
    add(a, steps);
    auto end = Clock::now();
    worker.join();
    auto expected = steps + 1024;
    if ((&a == &b ? a.load() != 2 * expected : a.load() != expected || b.load() != expected)
        || peer_after != peer) throw std::runtime_error("counter or peer check failed");
    auto overlap = nanos(std::min(end, peer_end) - std::max(start, peer_start));
    if (overlap <= 0) throw std::runtime_error("workers did not overlap; increase --steps");
    std::cout << "{\"units\":" << 2 * steps << ",\"elapsed_ns\":" << nanos(std::max(end, peer_end) - std::min(start, peer_start))
              << ",\"anchor_ns\":" << nanos(end-start) << ",\"peer_ns\":" << nanos(peer_end-peer_start)
              << ",\"overlap_ns\":" << overlap << ",\"peer_after\":" << peer_after
              << ",\"cycles\":null,\"cpu_before\":" << first << ",\"cpu_after\":" << current_cpu() << "}\n";
}

static void run_batch(std::size_t rounds, int peer, unsigned line, unsigned lines, const std::string &mode)
{
    const unsigned stride = line / sizeof(std::uint64_t);
    std::vector<std::uint64_t> buffer(std::size_t(lines) * stride + stride, 1);
    void *base = buffer.data();
    auto space = buffer.size() * sizeof(std::uint64_t);
    if (!std::align(line, std::size_t(lines) * line, base, space)) throw std::runtime_error("alignment failed");
    auto *data = static_cast<volatile std::uint64_t *>(base);
    alignas(256) std::atomic<int> published{0};
    alignas(256) std::atomic<int> consumed{0};
    const int warm = 16, total = static_cast<int>(rounds) + warm;
    const bool write = mode == "peer-write", read = mode == "peer-read";
    const bool local = mode == "self-read", timer_only = mode == "timer";
    auto scan = [&] {
        std::uint64_t sum = 0;
        for (unsigned i = 0; i < lines; ++i) sum += data[i * stride];
        return sum;
    };
    int peer_after = -1;
    std::thread producer([&] {
        if (!pin(peer)) { published.store(-1); return; }
        for (int r = 1; r <= total; ++r) {
            while (consumed.load(std::memory_order_acquire) != r - 1) {}
            if (write) for (unsigned i = 0; i < lines; ++i) data[i * stride] = r;
            if (read) scan();
            published.store(r, std::memory_order_release);
        }
        peer_after = current_cpu();
    });
    const int first = current_cpu();
    bool valid = true;
    Clock::duration elapsed{};
    Clock::time_point batch_start;
    for (int r = 1; r <= total; ++r) {
        if (r == warm + 1) batch_start = Clock::now();
        int seen;
        do { seen = published.load(std::memory_order_acquire); } while (seen != r && seen >= 0);
        if (seen < 0) { producer.join(); throw std::runtime_error("peer pin failed"); }
        if (local) scan();
        auto start = Clock::now();
        auto sum = timer_only ? 0 : scan();
        auto stop = Clock::now();
        if (r > warm) elapsed += stop - start;
        valid &= timer_only || sum == std::uint64_t(lines) * (write ? r : 1);
        consumed.store(r, std::memory_order_release);
    }
    const auto batch_end = Clock::now();
    producer.join();
    if (!valid || peer_after != peer || nanos(elapsed) <= 0) throw std::runtime_error("batch validation failed");
    std::cout << "{\"units\":" << rounds << ",\"elapsed_ns\":" << nanos(elapsed)
              << ",\"exchange_ns\":" << nanos(batch_end - batch_start)
              << ",\"peer_after\":" << peer_after << ",\"cycles\":null,\"cpu_before\":" << first
              << ",\"cpu_after\":" << current_cpu() << "}\n";
}

static void run_returns(std::size_t steps, unsigned depth, bool deep)
{
#ifdef PROBE_GNU_ISA
    auto chain = select_calls(depth, deep);
    const std::size_t rounds = std::max<std::size_t>(1, steps / depth);
    const std::uint32_t per_chain = depth * (depth + 1) / 2;
    std::uint32_t x = 0;
    for (int i = 0; i < 32; ++i) x = chain(x);
    if (x != 32 * per_chain) throw std::runtime_error("call warmup failed");
    Measure t(true, true);
    t.begin();
    for (std::size_t r = 0; r < rounds; ++r) x = chain(x);
    t.end();
    t.emit(rounds * depth, x == std::uint32_t((rounds + 32) * per_chain));
#else
    (void)steps; (void)depth; (void)deep;
    throw std::runtime_error("returns needs GCC or Clang with GNU assembly barriers");
#endif
}

static void run_forward(std::size_t steps, unsigned seed, unsigned line, const std::string &name)
{
#ifdef PROBE_FORWARD_ASM
    const auto l = forwarding::layout(name, line);
    const auto kernel = forwarding::select(l);
    forwarding::Buffer actual, expected;
    actual.reset(seed);
    expected.reset(seed);
    const std::size_t blocks = (steps + 7) / 8;
    auto *s = actual.bytes.data() + l.store_offset;
    auto *p = actual.bytes.data() + l.load_offset;
    const auto start = forwarding::initial(seed);
    const auto target = forwarding::reference(expected, l, start, 8 * blocks);
    kernel(s, p, start, 256);
    actual.reset(seed);
    Measure timer;
    timer.begin();
    const auto result = kernel(s, p, start, blocks);
    timer.end();
    timer.emit(8 * blocks, result == target && actual.bytes == expected.bytes);
#else
    (void)steps; (void)seed; (void)line; (void)name;
    throw std::runtime_error("forward needs GCC or Clang with x86-64 or AArch64 GNU assembly");
#endif
}

static void run_fma(std::size_t steps, unsigned seed, const std::string &name)
{
#ifdef PROBE_FMA_ASM
    fma_paths::check_support();
    if (name != "addend" && name != "multiplicand") throw std::runtime_error("unknown FMA path");
    const bool addend = name == "addend";
    const auto kernel = addend ? fma_paths::addend : fma_paths::multiplicand;
    const double start = 1.125 + (seed % 8) * 0.25;
    const double a = -1.0, b = 0.25;
    // Exact binary fractions. Neither chain ever reaches zero or a subnormal.
    const auto expected = [&](std::size_t n) {
        return addend ? start - 0.25 * n : ((n & 1U) ? b - start : start);
    };
    for (std::size_t n : {2049U, 2050U})
        if (kernel(start, a, b, n) != expected(n)) throw std::runtime_error("FMA warmup checksum failed");
    Measure timer;
    timer.begin();
    const double result = kernel(start, a, b, steps);
    timer.end();
    if (result != expected(steps)) throw std::runtime_error("FMA result checksum failed");
    if (timer.elapsed_ns <= 0) throw std::runtime_error("FMA window below timer resolution; increase --steps");
    timer.emit(steps, true);
#else
    (void)steps; (void)seed; (void)name;
    throw std::runtime_error("fma needs GCC or Clang with x86-64 or AArch64 GNU assembly");
#endif
}

// Internal protocol used by probe.py. Python validates dimensions before launch.
#ifdef PRF_SWEEP
#include "prf_driver.hpp"
#else
int main(int argc, char **argv)
{
    try {
        if (argc != 10) throw std::runtime_error("invoke through probe.py");
        const std::string mode = argv[1];
        int cpu = std::stoi(argv[2]), peer = std::stoi(argv[3]);
        std::size_t steps = std::stoul(argv[4]);
        if (!steps || !pin(cpu)) throw std::runtime_error("invalid step count or anchor CPU pin");
        unsigned seed = std::stoul(argv[5]);
        const std::string variant = argv[9];
        if (mode == "handoff" && peer >= 0 && cpu >= 0 && peer != cpu) run_handoff(steps, peer);
        else if (mode == "sharing") run_sharing(steps, peer, std::stoul(argv[7]), variant);
        else if (mode == "batch") run_batch(steps, peer, std::stoul(argv[7]), std::stoul(argv[6]), variant);
        else if (mode == "cache" || mode == "window")
            run_memory(mode, steps, seed, std::stoul(argv[6]), std::stoul(argv[7]), std::stoul(argv[8]), variant == "gpr");
        else if (mode == "branch") run_branch(steps, seed, variant == "shuffled");
        else if (mode == "returns") run_returns(steps, std::stoul(argv[8]), variant == "nested");
        else if (mode == "forward") run_forward(steps, seed, std::stoul(argv[7]), variant);
        else if (mode == "fma") run_fma(steps, seed, variant);
        else throw std::runtime_error("invalid probe or CPU pair");
        return 0;
    } catch (const std::exception &e) {
        std::cerr << e.what() << "\n";
        return 2;
    }
}
#endif
