"""最小 dex 解析器：找出某个类在哪个 dex 里被 *定义*（class_def），并列出其方法/访问标志。

用法:
    python tools\dexscan.py TPDataTransportMgr
    python tools\dexscan.py datatransport --dex classes13

只依赖标准库。用于避免对 34 个 dex 全部跑 baksmali（每个 20-40 秒）。
"""
import io
import re
import struct
import sys
import zipfile

APK = r"F:\浏览器下载\APK\腾讯视频-手机.apk"

ACC_NATIVE = 0x100
ACC_ABSTRACT = 0x400
ACC_STATIC = 0x8


def uleb(buf, off):
    result = 0
    shift = 0
    while True:
        b = buf[off]
        off += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, off
        shift += 7


class Dex:
    def __init__(self, data):
        self.b = data
        (self.string_ids_size, self.string_ids_off,
         self.type_ids_size, self.type_ids_off,
         self.proto_ids_size, self.proto_ids_off,
         self.field_ids_size, self.field_ids_off,
         self.method_ids_size, self.method_ids_off,
         self.class_defs_size, self.class_defs_off) = struct.unpack_from("<12I", data, 0x38)

    def string(self, idx):
        off = struct.unpack_from("<I", self.b, self.string_ids_off + idx * 4)[0]
        n, off = uleb(self.b, off)
        end = self.b.index(b"\x00", off)
        return self.b[off:end].decode("utf-8", "replace")

    def type_name(self, idx):
        return self.string(struct.unpack_from("<I", self.b, self.type_ids_off + idx * 4)[0])

    def method_id(self, idx):
        cls, proto, name = struct.unpack_from("<HHI", self.b, self.method_ids_off + idx * 8)
        return self.type_name(cls), self.string(name)

    def class_defs(self):
        for i in range(self.class_defs_size):
            base = self.class_defs_off + i * 32
            (class_idx, access, super_idx, _if, _src, _ann,
             class_data_off, _sv) = struct.unpack_from("<8I", self.b, base)
            yield class_idx, access, super_idx, class_data_off

    def class_data(self, off):
        """返回 (direct_methods, virtual_methods)，每项 (method_idx, access, code_off)。"""
        static_f, off = uleb(self.b, off)
        inst_f, off = uleb(self.b, off)
        direct_n, off = uleb(self.b, off)
        virtual_n, off = uleb(self.b, off)
        for _ in range(static_f + inst_f):
            _idx_diff, off = uleb(self.b, off)
            _acc, off = uleb(self.b, off)
        out = []
        for count in (direct_n, virtual_n):
            idx = 0
            group = []
            for _ in range(count):
                diff, off = uleb(self.b, off)
                acc, off = uleb(self.b, off)
                code_off, off = uleb(self.b, off)
                idx += diff
                group.append((idx, acc, code_off))
            out.append(group)
        return out


def flags_str(acc):
    s = []
    if acc & ACC_STATIC:
        s.append("static")
    if acc & ACC_NATIVE:
        s.append("NATIVE")
    if acc & ACC_ABSTRACT:
        s.append("abstract")
    if acc & 0x1:
        s.append("public")
    if acc & 0x2:
        s.append("private")
    if acc & 0x4:
        s.append("protected")
    return ",".join(s) or hex(acc)


def main():
    needle = sys.argv[1] if len(sys.argv) > 1 else "TPDataTransportMgr"
    only = None
    if "--dex" in sys.argv:
        only = sys.argv[sys.argv.index("--dex") + 1]

    z = zipfile.ZipFile(APK)
    names = sorted((n for n in z.namelist() if re.match(r"classes\d*\.dex$", n)),
                   key=lambda n: int(re.search(r"(\d+)", n).group(1)) if re.search(r"(\d+)", n) else 0)
    hits = 0
    for n in names:
        if only and n != only:
            continue
        d = Dex(z.read(n))
        for class_idx, access, super_idx, cd_off in d.class_defs():
            desc = d.type_name(class_idx)
            if needle.lower() not in desc.lower():
                continue
            hits += 1
            print(f"=== DEFINE {n}  {desc}  (class_acc={hex(access)})  super={d.type_name(super_idx)}")
            if cd_off == 0:
                print("    (no class_data)")
                continue
            direct, virtual = d.class_data(cd_off)
            for label, group in (("direct", direct), ("virtual", virtual)):
                for midx, acc, code_off in group:
                    _cls, mname = d.method_id(midx)
                    print(f"    [{label:7s}] {mname:45s} {flags_str(acc):28s} code_off={code_off}")
    if not hits:
        print(f"没有 class_def 匹配 {needle!r}")


if __name__ == "__main__":
    main()
