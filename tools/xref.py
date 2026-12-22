"""在 .so 的代码段里找「引用某个 vaddr」的指令（adrp + add/ldr 组合）。

用法:
    python tools\\xref.py libDownloadProxy.so 0x71ae90 0x71ae98 0x721074
"""
import sys

from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
from elftools.elf.elffile import ELFFile

SO_DIR = r"D:\NET\ai\media-service\temp\native\_so2"


def main():
    so = sys.argv[1]
    path = so if "\\" in so else SO_DIR + "\\" + so
    targets = set(int(a, 0) for a in sys.argv[2:])
    with open(path, "rb") as f:
        elf = ELFFile(f)
        text = elf.get_section_by_name(".text")
        base = text["sh_addr"]
        code = text.data()
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    md.detail = True
    hits = {}
    pend = {}  # reg -> (page, addr_of_adrp)
    for ins in md.disasm(code, base):
        m = ins.mnemonic
        if m == "adrp":
            reg = ins.reg_name(ins.operands[0].reg)
            pend[reg] = (ins.operands[1].imm, ins.address)
            continue
        if m in ("add", "ldr", "str", "ldrb", "ldrh", "ldrsw", "strb", "strh", "ldurb", "sturb"):
            ops = ins.operands
            # add xD, xS, #imm
            if m == "add" and len(ops) == 3 and ops[2].type == 2:  # imm
                dst = ins.reg_name(ops[0].reg)
                src = ins.reg_name(ops[1].reg)
                if src in pend:
                    addr = pend[src][0] + ops[2].imm
                    if addr in targets:
                        hits.setdefault(addr, []).append((ins.address, f"add {dst},{src},#{ops[2].imm:#x}"))
                    pend[dst] = (pend[src][0], ins.address)
                continue
            if m.startswith("ldr") or m.startswith("str"):
                if len(ops) >= 2 and ops[1].type == 3:  # mem
                    src = ins.reg_name(ops[1].mem.base)
                    if src in pend:
                        addr = pend[src][0] + ops[1].mem.disp
                        if addr in targets:
                            hits.setdefault(addr, []).append((ins.address, f"{m} {ins.op_str}"))
    for t in sorted(targets):
        print(f"--- 引用 {t:#x}: {len(hits.get(t, []))} 处")
        for a, txt in hits.get(t, []):
            print(f"    {a:#010x}  {txt}")


if __name__ == "__main__":
    main()
