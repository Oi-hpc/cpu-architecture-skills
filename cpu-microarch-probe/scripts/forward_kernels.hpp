#pragma once
#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <string>

// All accesses are within two cache lines of this private, initialized buffer.
namespace forwarding {
struct alignas(4096) Buffer {
    std::array<unsigned char, 4096 + 32> bytes;
    void reset(unsigned seed) {
        for (std::size_t i = 0; i < bytes.size(); ++i)
            bytes[i] = static_cast<unsigned char>(i * 37 + seed);
    }
};

struct Layout { unsigned store_bytes, load_bytes, store_offset, load_offset; };
inline Layout layout(const std::string &name, unsigned line) {
    if (line < 32 || line > 4096 || (line & (line - 1)))
        throw std::runtime_error("line size must be a power of two between 32 and 4096");
    if (name == "match8") return {8,8,0,0};
    if (name == "match4") return {4,4,0,0};
    if (name == "contained-low") return {8,4,0,0};
    if (name == "contained-high") return {8,4,0,4};
    if (name == "narrow-wide") return {4,8,0,0};
    if (name == "partial8") return {8,8,0,4};
    if (name == "disjoint") return {8,8,0,16};
    if (name == "unaligned8") return {8,8,4,4};
    if (name == "split8") return {8,8,line-4,line-4};
    throw std::runtime_error("unknown forwarding layout");
}
inline std::uint64_t initial(unsigned seed) {
    return UINT64_C(0x243f6a8885a308d3) ^ seed;
}
inline std::uint64_t reference(Buffer &b, Layout l, std::uint64_t value, std::size_t steps) {
    while (steps--) {
        value = ((value >> 29) | (value << 35)) + 1;
        auto narrow = static_cast<std::uint32_t>(value);
        if (l.store_bytes == 8) std::memcpy(b.bytes.data() + l.store_offset, &value, 8);
        else std::memcpy(b.bytes.data() + l.store_offset, &narrow, 4);
        if (l.load_bytes == 8) std::memcpy(&value, b.bytes.data() + l.load_offset, 8);
        else {
            std::memcpy(&narrow, b.bytes.data() + l.load_offset, 4);
            value = narrow;
        }
    }
    return value;
}

#if (defined(__GNUC__) || defined(__clang__)) && !defined(_MSC_VER) && (defined(__aarch64__) || defined(__x86_64__))
#define PROBE_FORWARD_ASM 1
using Kernel = std::uint64_t (*)(void *, const void *, std::uint64_t, std::size_t);
#ifdef __aarch64__
#define FW_MATH "ror %[v], %[v], #29\n\tadd %[v], %[v], #1\n\t"
#define FW_S8 "str %[v], [%[s]]\n\t"
#define FW_S4 "str %w[v], [%[s]]\n\t"
#define FW_L8 "ldr %[v], [%[l]]\n\t"
#define FW_L4 "ldr %w[v], [%[l]]\n\t"
#define FW_NEXT "subs %[n], %[n], #1\n\tb.ne 1b\n\t"
#else
#define FW_MATH "rorq $29, %[v]\n\taddq $1, %[v]\n\t"
#define FW_S8 "movq %[v], (%[s])\n\t"
#define FW_S4 "movl %k[v], (%[s])\n\t"
#define FW_L8 "movq (%[l]), %[v]\n\t"
#define FW_L4 "movl (%[l]), %k[v]\n\t"
#define FW_NEXT "subq $1, %[n]\n\tjnz 1b\n\t"
#endif
#define FW_KERNEL(name, store_insn, load_insn) \
    static __attribute__((noinline)) std::uint64_t name(void *s, const void *l, \
        std::uint64_t value, std::size_t blocks) { \
        asm volatile("1:\n\t.rept 8\n\t" FW_MATH store_insn load_insn ".endr\n\t" FW_NEXT \
            : [v] "+&r"(value), [n] "+&r"(blocks) : [s] "r"(s), [l] "r"(l) : "cc", "memory"); \
        return value; \
    }
FW_KERNEL(store8_load8, FW_S8, FW_L8)
FW_KERNEL(store8_load4, FW_S8, FW_L4)
FW_KERNEL(store4_load8, FW_S4, FW_L8)
FW_KERNEL(store4_load4, FW_S4, FW_L4)
#undef FW_KERNEL
#undef FW_MATH
#undef FW_S8
#undef FW_S4
#undef FW_L8
#undef FW_L4
#undef FW_NEXT

inline Kernel select(Layout l) {
    if (l.store_bytes == 8) return l.load_bytes == 8 ? store8_load8 : store8_load4;
    return l.load_bytes == 8 ? store4_load8 : store4_load4;
}
#endif
} // namespace forwarding
