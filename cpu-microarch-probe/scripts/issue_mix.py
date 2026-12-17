"""AArch64 issue envelopes and sibling pressure. Used by review_probe."""
PAIRS = (("add","mul"), ("add","shift"), ("add","branch"), ("add","load"),
         ("mul","shift"), ("mul","branch"), ("load","mul"),
         ("fadd","fmul"), ("fadd","vfma"), ("add","vfma"), ("load","vfma"))
RATIOS = (0, 1, 2, 3, 4, 6, 8, 9, 10, 11, 12)


def loop(kind, i):
    # Write-only destinations except for the explicit FMA accumulator.
    d = 4 + i % 12
    q = 16 + i % 16
    return {"add": f"add x{d},x1,#1", "mul": f"mul x{d},x1,x2",
            "shift": f"eor x{d},x1,x2,lsl #3", "branch": "b 2f\n2:",
            "load": f"ldr x{d},[x1,#{64*(i%16)}]",
            "fadd": f"fadd s{q},s0,s1", "fmul": f"fmul s{q},s0,s1",
            "vfma": f"fmla v{q}.4s,v0.4s,v1.4s"}[kind]


def build(kernel, basic, jobs, panels):
    def make(label, x, body):
        setup = ["movi v0.4s,#0", "fmov v1.4s,#1.0"]
        setup += [f"movi v{j}.4s,#0" for j in range(16,32)]
        return kernel(label, x, setup+basic(body), 64, len(body), len(body)+2, "ops/cycle")

    if "ports" in panels:
        for a,b in PAIRS:
            for ratio in RATIOS:
                counts = {a:0,b:0}
                body = []
                for j in range(192):
                    op = b if (j+1)*ratio//12 != j*ratio//12 else a
                    body.append(loop(op, counts[op]))
                    counts[op] += 1
                k = make(a+"_"+b, ratio, body)
                jobs.append([k,"alone",k,0,0])

    if "gradient" in panels:
        for front in ("add","mul","vfma","load"):
            base = make(front,0,[loop(front,i) for i in range(192)])
            jobs.append([base,"alone",base,0,0])
            for peer in ("add","vfma"):
                for chains in (1,2,3,4,6,8,12):
                    def step(i):
                        d = 4+i%chains
                        q = 16+i%chains
                        return (f"add x{d},x{d},#1" if peer=="add" else
                                f"fmla v{q}.4s,v0.4s,v1.4s")
                    k = make(peer+"_peer",chains,[step(i) for i in range(192)])
                    jobs.append([base,"tiny",k,0,0])
