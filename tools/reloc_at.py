"""查某个 vaddr 在 .rela.dyn 里的重定位（看静态初始化指向哪里）。

用法:
    python tools\\reloc_at.py libDownloadProxy.so 0x71ae90 0x71ae98 0x721074
"""
import sys

from elftools.elf.elffile import ELFFile

SO_DIR = r"D:\NET\ai\media-service\temp\native\_so2"


def main():
    so = sys.argv[1]
    path = so if "\\" in so else SO_DIR + "\\" + so
    want = set(int(a, 0) for a in sys.argv[2:])
    with open(path, "rb") as f:
        elf = ELFFile(f)
        for secname in (".rela.dyn", ".rela.plt"):
            sec = elf.get_section_by_name(secname)
            if sec is None:
                continue
            for r in sec.iter_relocations():
                if r["r_offset"] in want:
                    print(f"{secname}  offset={r['r_offset']:#x}  type={r['r_info_type']}  "
                          f"addend={r['r_addend']:#x}" if r.is_RELA() else
                          f"{secname}  offset={r['r_offset']:#x}  type={r['r_info_type']}")


if __name__ == "__main__":
    main()
