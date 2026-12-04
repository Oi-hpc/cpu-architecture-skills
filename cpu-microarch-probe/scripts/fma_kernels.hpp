#pragma once
#include <cstddef>
#include <stdexcept>

#if (defined(__GNUC__) || defined(__clang__)) && !defined(_MSC_VER) && (defined(__aarch64__) || defined(__x86_64__))
#define PROBE_FMA_ASM 1

#if defined(__x86_64__)
#include <cpuid.h>
#elif defined(__linux__) && __has_include(<asm/hwcap.h>) && __has_include(<sys/auxv.h>)
#define PROBE_FMA_LINUX_HWCAP 1
#include <asm/hwcap.h>
#include <sys/auxv.h>
#endif

namespace fma_paths {
inline void check_support() {
#if defined(__x86_64__)
    unsigned eax, ebx, ecx, edx;
    if (!__get_cpuid(1, &eax, &ebx, &ecx, &edx) || !(ecx & bit_AVX) || !(ecx & bit_FMA))
        throw std::runtime_error("fma requires x86-64 AVX and FMA3 (CPUID leaf 1)");
    if (!(ecx & bit_OSXSAVE))
        throw std::runtime_error("fma requires operating-system AVX support (CPUID.OSXSAVE)");
    // XGETBV is legal after the OSXSAVE check. AVX requires XMM and YMM state.
    asm volatile("xgetbv" : "=a"(eax), "=d"(edx) : "c"(0));
    if ((eax & 6U) != 6U)
        throw std::runtime_error("fma requires XMM and YMM state enabled in XCR0");
#elif defined(PROBE_FMA_LINUX_HWCAP)
    if (!(getauxval(AT_HWCAP) & HWCAP_FP))
        throw std::runtime_error("fma requires AArch64 scalar floating point (HWCAP_FP)");
#elif defined(__linux__)
    throw std::runtime_error("fma needs Linux AArch64 HWCAP and auxv headers for the FP capability check");
#endif
}

// The destination always carries the previous result. No moves or loads occur
// between adjacent fused instructions in either eight-instruction block.
#ifdef __aarch64__
#define FMA_ACC "fmadd %d[v], %d[a], %d[b], %d[v]\n\t"
#define FMA_MUL "fmadd %d[v], %d[v], %d[a], %d[b]\n\t"
#define FMA_NEXT "subs %[n], %[n], #1\n\tb.ne 1b\n\t"
#define FMA_RW "+&w"
#define FMA_IN "w"
#else
// AT&T order. 231 uses the old destination as addend and 213 as multiplicand.
#define FMA_ACC "vfmadd231sd %[a], %[b], %[v]\n\t"
#define FMA_MUL "vfmadd213sd %[b], %[a], %[v]\n\t"
#define FMA_NEXT "subq $1, %[n]\n\tjnz 1b\n\t"
#define FMA_RW "+&x"
#define FMA_IN "x"
#endif

#define FMA_KERNEL(name, op) \
    static __attribute__((noinline)) double name(double value, double a, double b, std::size_t steps) { \
        std::size_t blocks = steps / 8; \
        if (blocks) { \
            asm volatile("1:\n\t.rept 8\n\t" op ".endr\n\t" FMA_NEXT \
                : [v] FMA_RW(value), [n] "+&r"(blocks) : [a] FMA_IN(a), [b] FMA_IN(b) : "cc"); \
        } \
        for (std::size_t left = steps % 8; left; --left) \
            asm volatile(op : [v] FMA_RW(value) : [a] FMA_IN(a), [b] FMA_IN(b)); \
        return value; \
    }
FMA_KERNEL(addend, FMA_ACC)
FMA_KERNEL(multiplicand, FMA_MUL)
#undef FMA_KERNEL
#undef FMA_ACC
#undef FMA_MUL
#undef FMA_NEXT
#undef FMA_RW
#undef FMA_IN
} // namespace fma_paths
#endif
