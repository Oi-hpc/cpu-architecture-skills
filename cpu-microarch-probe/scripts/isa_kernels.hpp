// Native hot loops for GCC or Clang in GNU assembly mode.
#pragma once
#include <cstdint>
#include <stdexcept>
#include <utility>

#if (defined(__GNUC__) || defined(__clang__)) && !defined(_MSC_VER) && (defined(__x86_64__) || defined(__i386__))
#define PROBE_GNU_ISA 1
#define LOAD_A "mov (%[a]), %[a]\n\t"
#define LOAD_B "mov (%[b]), %[b]\n\t"
#define WRITE_GPR "lea 1(%[base]), %[dst]\n\t"
#define COUNT_DOWN "sub $1, %[n]\n\tjnz 1b\n\t"
#define BALANCED_BRANCH "test %[bit], %[bit]\n\tjz 1f\n\tadd $3, %[sum]\n\tjmp 2f\n1:\tadd $1, %[sum]\n\tjmp 2f\n2:"
#elif (defined(__GNUC__) || defined(__clang__)) && !defined(_MSC_VER) && (defined(__aarch64__) || defined(__arm__))
#define PROBE_GNU_ISA 1
#define LOAD_A "ldr %[a], [%[a]]\n\t"
#define LOAD_B "ldr %[b], [%[b]]\n\t"
#define WRITE_GPR "add %[dst], %[base], #1\n\t"
#define COUNT_DOWN "subs %[n], %[n], #1\n\tbne 1b\n\t"
#if defined(__aarch64__)
#define BALANCED_BRANCH "cmp %w[bit], #0\n\tb.eq 1f\n\tadd %w[sum], %w[sum], #3\n\tb 2f\n1:\tadd %w[sum], %w[sum], #1\n\tb 2f\n2:"
#else
#define BALANCED_BRANCH "cmp %[bit], #0\n\tbeq 1f\n\tadd %[sum], %[sum], #3\n\tb 2f\n1:\tadd %[sum], %[sum], #1\n\tb 2f\n2:"
#endif
#endif

struct Node { Node *volatile next; };
struct Pair { Node *a; Node *b; };

#ifdef PROBE_GNU_ISA
#define FILL(body) ".rept %c[gap]\n\t" body ".endr\n\t"
#define TWO_STREAMS(body) __asm__ volatile ( \
    "1:\n\t" LOAD_A FILL(body) LOAD_B FILL(body) COUNT_DOWN \
    : [a] "+&r"(p.a), [b] "+&r"(p.b), [n] "+&r"(n), [dst] "=&r"(scratch) \
    : [gap] "i"(Gap), [base] "r"(base) : "cc", "memory")

template<unsigned Gap, bool Writes>
__attribute__((noinline)) static Pair window_loop(Pair p, std::uintptr_t n)
{
    std::uintptr_t scratch;
    const std::uintptr_t base = 17;
    if constexpr (Writes) { TWO_STREAMS(WRITE_GPR); }
    else { TWO_STREAMS("nop\n\t"); }
    return p;
}

using Window = Pair (*)(Pair, std::uintptr_t);
static Window select_window(unsigned gap, bool writes)
{
    switch (gap) {
#define GAP(n) case n: return writes ? window_loop<n, true> : window_loop<n, false>;
#include "gaps.inc"
#undef GAP
    default: throw std::runtime_error("window gap was not included in this build");
    }
}

__attribute__((noinline)) static std::uint32_t branch_loop(const unsigned char *pattern, std::size_t steps)
{
    std::uint32_t sum = 0;
    for (std::size_t i = 0; i < steps; ++i) {
        std::uint32_t bit = pattern[i % 4096];
        __asm__ volatile (BALANCED_BRANCH : [sum] "+r"(sum) : [bit] "r"(bit) : "cc");
    }
    return sum;
}

// Distinct return PCs and live post-call work. The flat control uses the same
// number of leaf calls and the same additions, with a shallow live call stack.
template<unsigned N>
__attribute__((noinline)) static std::uint32_t nested(std::uint32_t x)
{
    if constexpr (N > 1) x = nested<N - 1>(x);
    __asm__ volatile ("" : "+r"(x));
    return x + N;
}

template<unsigned N>
__attribute__((noinline)) static std::uint32_t leaf(std::uint32_t x)
{
    __asm__ volatile ("" : "+r"(x));
    return x + N;
}

template<unsigned... I>
__attribute__((always_inline)) inline static std::uint32_t flat(std::uint32_t x, std::integer_sequence<unsigned, I...>)
{
    ((x = leaf<I + 1>(x)), ...);
    return x;
}

template<unsigned N, bool Nested>
__attribute__((noinline)) static std::uint32_t calls(std::uint32_t x)
{
    if constexpr (Nested) x = nested<N>(x);
    else x = flat(x, std::make_integer_sequence<unsigned, N>{});
    __asm__ volatile ("" : "+r"(x));
    return x;
}

using Calls = std::uint32_t (*)(std::uint32_t);
static Calls select_calls(unsigned depth, bool deep)
{
    switch (depth) {
#define DEPTH(n) case n: return deep ? calls<n, true> : calls<n, false>;
#include "depths.inc"
#undef DEPTH
    default: throw std::runtime_error("call depth was not included in this build");
    }
}
#endif
