"""Generate fixed-address branch experiments for Linux AArch64 and x86-64."""
import math


def grid(raw, default, ceiling):
    values = sorted(set(map(int, raw.split(",")))) if raw else default
    if not values or min(values) < 1 or max(values) > ceiling:
        raise ValueError(f"expected values in [1,{ceiling}]")
    return values


def cases(kind, args):
    out = []

    def add(sites, length, targets, modes, step=0, offset=0):
        if length and (length % 2 or (targets and length % targets)):
            raise ValueError("use even periods divisible by the target count")
        total = math.lcm(sites, 16) if kind == "tlb" else sites * max(1, length)
        work = total * max(4 if length else 16, math.ceil(args.work / total))
        if work > 16777216:
            raise ValueError("excessive work per cell")
        for mode in modes:
            out.append(
                dict(
                    sites=sites,
                    period=length,
                    choices=targets,
                    mode=mode,
                    work=work,
                    stride=step,
                    offset=offset,
                )
            )

    if kind == "direction":
        for n in grid(args.sites, [1, 4, 16, 64, 256, 512], 512):
            for p in grid(
                args.periods,
                [8, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768],
                1048576,
            ):
                if n * p <= args.max_pattern:
                    add(
                        n,
                        p,
                        0,
                        ("alternate", "phase", "blocks", "shuffle", "zero"),
                        offset=args.branch_offset,
                    )
    elif kind == "indirect":
        for n in grid(args.sites, [1, 4, 16, 64], 128):
            for k in grid(args.targets, [2, 4, 8, 16, 32, 64], 128):
                if args.cycle_only and k >= 2:
                    add(n, 2 * k, k, ("fixed", "cycle"), offset=args.branch_offset)
                    continue
                if k < 2 or (k & (k - 1)):
                    raise ValueError("target count must be a power of two >=2")
                add(
                    n,
                    args.indirect_period,
                    k,
                    (
                        "fixed",
                        "cycle",
                        "random",
                        "unrelated",
                        "linked",
                        "fixed_unrelated",
                        "fixed_linked",
                    ),
                    offset=args.branch_offset,
                )
    elif kind == "fetch":
        offsets = sorted(set(map(int, args.offsets.split(","))))
        if any(x < 0 or x >= 4096 or x % 4 for x in offsets):
            raise ValueError("expect 4-byte aligned offsets in [0,4096)")
        for n in grid(
            args.sites,
            [32, 64, 128, 256, 512, 1024, 1536, 2048, 3072, 4096, 6144, 8192, 12288, 16384],
            65536,
        ):
            if n % 2:
                raise ValueError("mixed jump chains need even site counts")
            for s in grid(args.strides, [8, 16, 32, 64], 256):
                if s % 8:
                    raise ValueError("use multiples of 8 bytes")
                for offset in offsets:
                    add(n, 0, 0, ("jump", "cond", "mix", "linear"), s, offset)
        if sum(c["sites"] * c["stride"] for c in out) > 128 * 1024**2:
            raise ValueError("split this sweep into smaller code footprints")
    elif kind == "ras":
        for n in grid(args.depths, [1, 4, 8, 16, 24, 32, 40, 48, 64, 80, 96, 128], 256):
            for s in grid(args.call_strides, [16, 64, 128], 512):
                if s < 16 or s & (s - 1):
                    raise ValueError("expected power-of-two call spacing >= 16")
                add(n, 0, 0, ("flat", "nested"), s)
    elif kind == "tlb":
        pages = grid(
            args.pages,
            [
                16,
                32,
                48,
                64,
                80,
                96,
                112,
                128,
                160,
                192,
                224,
                256,
                320,
                384,
                512,
                768,
                1024,
                1536,
                2048,
                2560,
                3072,
                3584,
                4096,
                5120,
                6144,
                8192,
            ],
            16384,
        )
        if args.pte_groups:
            if args.base_only:
                raise ValueError("PTE permission groups require split THP")
            if not args.pages:
                pages = [64, 128, 160, 256, 384, 512, 768, 1024, 1536, 2048, 3072, 4096]
            if max(pages) > 4096:
                raise ValueError("limit permission groups to 4096 pages")
        for p in pages:
            if args.pte_groups:
                add(
                    p,
                    0,
                    0,
                    ["split"]
                    + [f"perm{g}" for g in [1, 2, 4, 8, 16, 32]]
                    + ["shift4_1", "shift4_2", "shift4_3", "shift8_2"],
                )
                continue
            add(
                p,
                0,
                0,
                ["compact", "dense", "column", "groups", "stride4"]
                + (
                    []
                    if args.base_only
                    else ["huge", "huge_column", "huge_groups", "split", "split_column", "split_groups"]
                ),
            )
    else:
        raise ValueError(kind)
    if not out:
        raise ValueError("empty sweep")
    return out


def branch_body(arm, sites, targets, hints):
    """A site reads one direction byte or a target/hint pair. Only forward local jumps."""
    code = []
    for i in range(sites):
        if not targets:
            if arm:
                code += [f"ldrb w3,[x1,#{i}]", "cbz w3,1f", "add x2,x2,#1", "1:"]
            else:
                code += [f"cmpb $0,{i}(%rsi)", "je 1f", "inc %rax", "1:"]
            continue
        if arm:
            code += [
                f"ldrb w3,[x1,#{2*i}]",
                f"ldrb w5,[x1,#{2*i+1}]",
                "adr x4,2f",
                "add x4,x4,x3,lsl #4",
            ]
        else:
            code += [
                f"movzbl {2*i}(%rsi),%edx",
                f"movzbl {2*i+1}(%rsi),%ecx",
                "lea 2f(%rip),%r8",
                "shl $4,%rdx",
                "add %rdx,%r8",
            ]
        for bit in range(min(4, targets.bit_length() - 1)):
            if arm:
                code += [f"tbz w5,#{bit},1f", "add x2,x2,#1", "1:"] if hints else ["nop", "nop"]
            else:
                code += (
                    [f"test ${1<<bit},%cl", "jz 1f", "inc %rax", "1:"] if hints else [".fill 8,1,0x90"]
                )
        code += ["br x4" if arm else "jmp *%r8", ".balign 16", "2:"]
        for j in range(targets):
            if arm:
                code += ["hint #36", f"add x2,x2,#{j+1}", "b 3f", "nop"]
            else:
                code += ["endbr64", f"add ${j+1},%rax", "jmp 3f", ".balign 16"]
        code.append("3:")
    return code


def branch(arm, name, n, k, hints, offset):
    code = ["hint #34", "mov x2,#0"] if arm else ["endbr64", "xor %eax,%eax"]
    step = n * (2 if k else 1)
    body = name + "_body"
    code += [".balign 64"] + (["nop"] * (offset // 4 if arm else offset))
    code += [body + ":"] + branch_body(arm, n, k, hints)
    if arm:
        code += [f"add x1,x1,#{step}", "subs x0,x0,#1", "b.ne " + body, "mov x0,x2", "ret"]
    else:
        code += [f"add ${step},%rsi", "dec %rdi", "jnz " + body, "ret"]
    return code


def fetch(arm, name, cell):
    """Each taken branch advances by exactly one site, including in mixed chains."""
    n, s, offset, mode = (cell[k] for k in ("sites", "stride", "offset", "mode"))
    body = name + "_body"
    code = (
        ["hint #34", "mov x2,#0", "b " + body]
        if arm
        else ["endbr64", "xor %eax,%eax", "test %rdi,%rdi", "jmp " + body]
    )
    code += [".balign 4096", f".space {offset}" if offset else "", body + ":"]
    if mode == "linear":
        code += (
            [f".fill {n*s//4},4,0xd503201f"]
            if arm
            else [f".rept {n*s//8}", ".byte 0x0f,0x1f,0x84,0,0,0,0,0", ".endr"]
        )
    else:
        modes = ("cond", "jump") if mode == "mix" else (mode,)
        code.append(f".rept {n//len(modes)}")
        for m in modes:
            if arm:
                # CBNZ x0 or B with an immediate displacement in units of four bytes.
                insn = (0xB5000000 | (s // 4) << 5) if m == "cond" else (0x14000000 | (s // 4))
                code += [f".inst {insn}", f".fill {s//4-1},4,0xd503201f"]
            else:
                size = 6 if m == "cond" else 5
                code += [
                    ".byte 0x0f,0x85" if m == "cond" else ".byte 0xe9",
                    f".long {s-size}",
                    f".fill {s-size},1,0x90",
                ]
        code.append(".endr")
    code.append(name + "_end:")
    code += (
        ["add x2,x2,#1", "subs x0,x0,#1", "b.eq 1f", "b " + body, "1:", "mov x0,x2", "ret"]
        if arm
        else ["inc %rax", "dec %rdi", "jnz " + body, "ret"]
    )
    return code


def returns(arm, name, cell):
    n, stride, nested = cell["sites"], cell["stride"], cell["mode"] == "nested"
    start = name + "_body"
    code = (
        ["hint #34", "mov x2,#0", "b " + start] if arm else ["endbr64", "xor %eax,%eax", "jmp " + start]
    )
    code += [f".balign {stride}", start + ":"]
    for i in range(n):
        after = i + 1
        call = f"{name}_{after}" if nested and after < n else name + "_leaf"
        to = (
            name + "_done"
            if (i == 0 if nested else after == n)
            else (name + "_leaf" if nested else f"{name}_{after}")
        )
        code += [f"{name}_{i}:"]
        if arm:
            code += ["str x30,[sp,#-16]!", "bl " + call, "ldr x30,[sp],#16", "b " + to]
        else:
            code += ["call " + call, ".byte 0xe9", f".long {to}-.-4"]
        code += [f".balign {stride}"]
    code += [name + "_leaf:", "ret", name + "_done:"]
    code += (
        ["add x2,x2,#1", "subs x0,x0,#1", "b.ne " + start, "mov x0,x2", "ret"]
        if arm
        else ["inc %rax", "dec %rdi", "jnz " + start, "ret"]
    )
    return code


def generate(out, isa, kind, cells):
    if kind == "tlb":
        ids = dict(
            compact=0,
            dense=1,
            column=2,
            groups=3,
            stride4=4,
            huge=11,
            huge_column=12,
            huge_groups=13,
            split=21,
            split_column=22,
            split_groups=23,
        )
        ids.update({f"perm{g}": 30 + g for g in [1, 2, 4, 8, 16, 32]})
        ids.update(shift4_1=101, shift4_2=102, shift4_3=103, shift8_2=104)
        for c in cells:
            c["id"] = ids[c["mode"]]
        pages = max(c["sites"] for c in cells)
        (out / "strategy_table.h").write_text(f"#define TLB_RUN\n#define MAX_PAGES {pages}\n")
        (out / "kernel.S").write_text('.section .note.GNU-stack,"",%progbits\n')
        return []
    arm = isa == "aarch64"
    source = [".text"]
    names = {}
    for cell in cells:
        n, k, mode = (cell[x] for x in ("sites", "choices", "mode"))
        hints = mode in ("linked", "unrelated", "fixed_unrelated", "fixed_linked")
        key = (
            (n, k, hints)
            if kind in ("direction", "indirect")
            else (n, cell["stride"], cell["offset"], mode)
        )
        if key not in names:
            idx = len(names)
            name = f"stim_{idx}"
            names[key] = idx
            source += [".balign 4096", ".global " + name, f".type {name},%function", name + ":"]
            if kind == "fetch":
                source += fetch(arm, name, cell)
            elif kind == "ras":
                source += returns(arm, name, cell)
            else:
                source += branch(arm, name, n, k, hints, cell["offset"])
            source.append(f".size {name},.-{name}")
        cell["id"] = names[key]
    source.append('.section .note.GNU-stack,"",%progbits')
    kernels = [f"stim_{i}" for i in range(len(names))]
    table = [f"extern uint64_t {k}(uint64_t,const uint8_t *);" for k in kernels]
    table.append("static const kernel_fn kernels[]={" + ",".join(kernels) + "};")
    (out / "strategy_table.h").write_text("\n".join(table) + "\n", encoding="ascii")
    (out / "kernel.S").write_text("\n".join(source) + "\n", encoding="ascii")
    return kernels
