"""AArch64 kernels for two outstanding misses and independent random streams."""
import hashlib
import re

# Only the full, LF-normalized, pinned AsmGen exports from the two supported upstream revisions.
EXPORTS = {
    "author/FaddNsq": "1c06a26e715f61ad87c0ed92e538c3ec0c4b12ddda707f6483d68e832566ccae",
    "author/LoadNsq": "b8ae5dad0567301b91fb801bed151c56a337d5b2dd398852da59bd4c9bdffecb",
    "author/MixLoadStoreSched": "d5531feb1fcfe434c6c4e65ab0c92a485ccde90f2f7d8214754e8553bec5a5b5",
    "author/StoreNsq": "44bf1b91887c9b5fc79d5b5a73a6964496e7e8b828b4a61a3f4c52869b16dd9f",
    "team/AddSchedTest": "faa8a93b73092d0fb7c96ec9f60e7428b7ca780ef3ff6b8d7c976e34c62ff6b0",
    "team/IntRfTest": "bea263ec4aba8ab37630faeb35521d36cb28c05d03a7c1550d563330a66d1d2e",
    "team/LdqStqTest": "36922f106ce416798fe8c3aab60418a3fa745a3f31435fd3d2dc354ced8f187a",
    "team/LdqTest": "0c6f6a1bccc63ba7f2d70d21841e2c613700f15bbe1f586f45d769b1dfcb55ad",
    "team/LoadSchedTest": "9baf0be71f089498eec0fd5e5219f284823bc985f6bee80dbf00c16c04a74ded",
    "team/RobTest": "43a518bf5e32f34aded336e1c5cd66abacc4239e27c99b3eeccd54b0daff2532",
    "team/StqTest": "e3aa5a59bc1afe30283df2b8ebd78982d262bf6e61a5921ce5d4a1a5dfb867d1",
    "team/VecRfTest": "ac63ea547419009a6b7f9137a9ca44c8c007883032c08e1a7031b92e0c3d46eb",
}
LIMITS = dict(
    nop=480,
    gpr=480,
    vec=480,
    ldq=256,
    stq=256,
    mix=256,
    add_wait=192,
    fadd_wait=192,
    load_wait=192,
    store_wait=192,
    mix_wait=192,
)
LANES = (1, 2, 4, 8, 12, 16, 20, 24)
FIXED = dict(
    add_fixed=104, fadd_fixed=104, vecmul_fixed=104, load_fixed=64, store_fixed=40, mix_fixed=64
)
LIMITS.update(FIXED)
LATE = {n.replace("_fixed", "_late"): n for n in FIXED}
LIMITS.update({n: FIXED[src] for n, src in LATE.items()})


# Extended scans are opt-in, so the default suite remains usable without SVE.
DEFAULT_VARIANTS = tuple(LIMITS)
MIXES = {"xv": "xv", "xvpc": "xxxvvvppc", "vxpc": "vpxcvpxvx",
         "xvpc_pad": "xxnxvvnvppcn", "xvp": "xxxvvvpp", "xc": "xxxc",
         "pred": "p", "flags": "c"}
# Same counts, but in a different order. Include a ready-first control.
for total in (64, 80, 96, 104):
    for order in ("head","tail","even"):
        LIMITS[f"fp_{total}_{order}"] = total
LIMITS.update({k:416 for k in MIXES})


def extra(name, gap):
    if name in MIXES:
        seq = MIXES[name]
        ops = {"x":"add x8,x1,#1", "v":"add v2.4s,v3.4s,v3.4s",
               "p":"ptrue p0.s", "c":"cmp x1,x2", "n":"nop"}
        # WHILELO would also update NZCV. Use a plain predicate write.
        return [ops[seq[j%len(seq)]] for j in range(gap)]
    _, num, order = name.split("_")
    total = int(num)
    def wait(j):
        if order=="head":
            return j < gap
        if order=="tail":
            return j >= total-gap
        return (j+1)*gap//total != j*gap//total
    return ["scvtf s1,w4"] + [
        "fadd s2,s1,s3" if wait(j) else "fadd s4,s3,s3" for j in range(total)]


def fixed(name, gap):
    # Hold work below the corresponding independent register or memory window.
    # All unblocked operations can issue without x4. No extra random B miss.
    total = FIXED[name]
    if name == "add_fixed":
        setup, wait, ready = [], "add x8,x4,#1", "add x9,x1,#1"
    elif name == "fadd_fixed":
        setup, wait, ready = ["scvtf s1,w4"], "fadd s2,s1,s3", "fadd s4,s3,s3"
    elif name == "vecmul_fixed":
        setup, wait, ready = (
            ["dup v1.4s,w4", "movi v3.4s,#3"],
            "mul v2.4s,v1.4s,v3.4s",
            "mul v4.4s,v3.4s,v3.4s",
        )
    else:
        setup = ["and x7,x4,#0x3c0", "add x7,x2,x7"]
        ops = []
        for i in range(total):
            is_store = name == "store_fixed" or (name == "mix_fixed" and i % 2)
            if is_store:
                ops.append("str w6,[x7,#1024]" if i < gap else "str w6,[x2,#2048]")
            else:
                ops.append("ldr w8,[x7]" if i < gap else "ldr w9,[x2,#2112]")
        return setup + ops
    return setup + [wait] * gap + [ready] * (total - gap)


def kernel(name, gap):
    """x0=iterations, x1=two disjoint rings, x2=hot scratch, x3=MLP heads."""
    if not 0 <= gap <= LIMITS[name]:
        raise ValueError((name, gap))
    before = ["mov w4,#0", "mov w5,#64", "mov w6,#1", "fmov s3,#1.0"]
    body = ["ldr w4,[x1,w4,uxtw #2]"]
    if name in ("load_wait", "store_wait", "mix_wait"):
        body += ["and x7,x4,#0x3c0", "add x7,x2,x7"]
    if name == "fadd_wait":
        body.append("scvtf s1,w4")
    if name in FIXED:
        body.extend(fixed(name, gap))
    elif name in LATE:
        # Rotate the blocked prefix behind the ready operations. Identical multiset.
        src = LATE[name]
        ops = fixed(src, gap)
        split = len(ops) - FIXED[src]
        body.extend(ops[:split] + ops[split + gap :] + ops[split : split + gap])
    if name not in DEFAULT_VARIANTS:
        body.extend(extra(name,gap))
    for i in range(0 if name in FIXED or name in LATE or name not in DEFAULT_VARIANTS else gap):
        load = f"ldr w8,[x2,#{64*(i%16)}]"
        store = f"str w6,[x2,#{1024+64*(i%16)}]"
        body.append(
            {
                "nop": "nop",
                "gpr": "add x8,x1,#1",
                "vec": "add v2.4s,v3.4s,v3.4s",
                "ldq": load,
                "stq": store,
                "mix": store if i % 2 else load,
                "add_wait": "add x8,x4,#1",
                "fadd_wait": "fadd s2,s1,s3",
                "load_wait": "ldr w8,[x7]",
                "store_wait": "str w6,[x7,#1024]",
                "mix_wait": "str w6,[x7,#1024]" if i % 2 else "ldr w8,[x7]",
            }[name]
        )
    body += ["ldr w5,[x1,w5,uxtw #2]", "dsb sy", "isb", "sub x0,x0,#1", "cbnz x0,1b"]
    return before + ["1:"] + body + ["orr x0,x4,x5,lsl #32", "ret"], len(body)


def mlp(k):
    # No x18 (platform register). Keep all chains live, including across loop iterations.
    if k not in LANES:
        raise ValueError(k)
    regs = (list(range(4, 18)) + list(range(19, 29)))[:k]
    pro, end = [], []
    for r in regs:
        if r >= 19:
            pro.append(f"str x{r},[sp,#-16]!")
            end.insert(0, f"ldr x{r},[sp],#16")
    pro += [f"ldr w{r},[x3,#{4*i}]" for i, r in enumerate(regs)]
    unroll = 48 // k
    body = [f"ldr w{r},[x1,w{r},uxtw #2]" for r in regs] * unroll + ["sub x0,x0,#1", "cbnz x0,1b"]
    save = [f"str w{r},[x3,#{4*i}]" for i, r in enumerate(regs)]
    return pro + ["1:"] + body + save + end + ["ret"], len(body), unroll


def exports(root, gaps):
    for key, sha in EXPORTS.items():
        folder, name = key.split("/")
        data = (root / folder / f"full-{name}.s").read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError(f"Unrecognized upstream assembly {key}")
        for i, (label, src) in enumerate(
            re.findall(r"(?ms)^(\w+):\n(.*?^\s*ret[ \t]*$)", data.decode())
        ):
            gap = i * 8
            if gap not in gaps:
                continue
            lines = [x.strip() for x in src.splitlines() if x.strip()]
            loop = lines[lines.index(label + "start:") + 1 :]
            trip = next(i + 1 for i, s in enumerate(loop) if s.startswith("cbnz "))
            if (
                loop[0] != "ldr w25, [x1, w25, uxtw #2]"
                or loop[trip - 5] != "ldr w26, [x1, w26, uxtw #2]"
            ):
                raise ValueError(label)
            # Keep the original loop intact. Record the ring endpoints outside it.
            lines.insert(lines.index("ldp x25, x26, [sp, #0x40]"), "orr x0,x25,x26,lsl #32")
            if name == "FaddNsq":
                lines[1:1] = ["str d15,[sp]"] + [
                    f"fmov s{r},wzr" for r in (0, 1, 2, 3, 17, 18, 19, 20)
                ]
                lines.insert(lines.index("add sp, sp, #0x50"), "ldr d15,[sp]")
            yield name, gap, lines, trip


def emit(out, gaps, names=DEFAULT_VARIANTS, streams=True, asmgen=None):
    cases, asm = [], [".text"]
    if any("p" in MIXES.get(n,"") for n in names):
        asm.append(".arch armv8.2-a+sve")
    header = ["typedef unsigned long (*fn)(unsigned long, unsigned *, unsigned *, unsigned *);"]

    def add(name, g, lines, trip, unroll=0):
        sym = f"q_{name}_{g}"
        cases.append(dict(name=name, gap=g, symbol=sym, trip=trip, unroll=unroll))
        asm.extend([".p2align 6", ".global " + sym, sym + ":", *lines])
        header.append(
            "extern unsigned long " + sym + "(unsigned long,unsigned *,unsigned *,unsigned *);"
        )

    for name in names:
        for g in gaps:
            if g <= LIMITS[name]:
                add(name, g, *kernel(name, g))
    if streams:
        for k in LANES:
            add("mlp", k, *mlp(k))
    if asmgen:
        for item in exports(asmgen, gaps):
            add(*item)
    asm.append('.section .note.GNU-stack,"",%progbits')
    header.append("static fn const run[] = {" + ",".join(c["symbol"] for c in cases) + "};")
    header.append(
        "static const unsigned lanes[] = {"
        + ",".join(str(c["gap"] if c["unroll"] else 0) for c in cases)
        + "};"
    )
    (out / "kernels.S").write_text("\n".join(asm) + "\n")
    (out / "cases.h").write_text("\n".join(header) + "\n")
    return cases
