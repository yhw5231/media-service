"""从 wire 生成的 ProtoAdapter smali 中还原 protobuf 字段编号。

适配两种情况：
  1. LoginRequest$ProtoAdapter_LoginRequest  （未混淆命名）
  2. LoginResponse$a                          （混淆命名，靠 EnclosingClass 注解定位 message）

用法: python proto_dump.py <smali_root> <包路径片段> [输出文件]
"""
import os
import re
import sys

IGET = re.compile(r'iget-object\s+(\w+),\s*(p\d|\w+),\s*L([\w/$]+);->(\w+):(L[\w/$]+;|\[?\w+;)')
CONST = re.compile(r'^const(?:/4|/16|)\s+(\w+),\s*(0x[0-9a-fA-F]+|-?\d+)')
ENC = re.compile(r'encodeWithTag|encodedSizeWithTag')
ENC_NAME = re.compile(r'EnclosingClass;\s*\n\s*value\s*=\s*L([\w/$]+);')


def parse_adapter(path: str) -> list[tuple[int, str, str]]:
    text = open(path, encoding='utf-8', errors='replace').read()
    lines = text.split('\n')
    regs_field: dict[str, tuple[str, str]] = {}
    regs_const: dict[str, int] = {}
    out: list[tuple[int, str, str]] = []
    for l in lines:
        s = l.strip()
        m = IGET.search(s)
        if m:
            regs_field[m.group(1)] = (m.group(4), m.group(5))
            continue
        m = CONST.search(s)
        if m:
            try:
                regs_const[m.group(1)] = int(m.group(2), 0)
            except ValueError:
                pass
            continue
        if ENC.search(s):
            m2 = re.search(r'\{([^{}]*)\}', s)
            if not m2:
                continue
            regs = [r.strip() for r in m2.group(1).split(',') if r.strip()]
            if len(regs) < 2:
                continue
            tagreg, valreg = regs[-2], regs[-1]
            tag = regs_const.get(tagreg)
            fld = regs_field.get(valreg)
            if tag is None or fld is None or fld[0] == 'unknownFields':
                continue
            out.append((tag, fld[0], fld[1]))
    return out


def message_name(path: str) -> str | None:
    text = open(path, encoding='utf-8', errors='replace').read(4000)
    m = ENC_NAME.search(text)
    if m:
        return m.group(1).split('/')[-1]
    base = os.path.basename(path)
    if '$ProtoAdapter_' in base:
        return base.split('$ProtoAdapter_')[0]
    return None


def main():
    root, needle = sys.argv[1], sys.argv[2]
    outpath = sys.argv[3] if len(sys.argv) > 3 else None
    result: dict[str, list[tuple[int, str, str]]] = {}
    for dirpath, _, files in os.walk(root):
        if needle and needle not in dirpath.replace('\\', '/'):
            continue
        for f in files:
            if not f.endswith('.smali'):
                continue
            if 'ProtoAdapter' not in f and '$' not in f:
                continue
            path = os.path.join(dirpath, f)
            head = open(path, encoding='utf-8', errors='replace').read(300)
            if 'ProtoAdapter' not in head:
                continue
            fields = parse_adapter(path)
            if not fields:
                continue
            msg = message_name(path)
            if not msg:
                continue
            result.setdefault(msg, []).extend(fields)

    lines = []
    for msg in sorted(result):
        flds = sorted(set(result[msg]))
        lines.append(msg + ':')
        for tag, name, typ in flds:
            short = typ.rstrip(';').split('/')[-1]
            lines.append(f'  {tag}: {name} ({short})')
    text = '\n'.join(lines)
    if outpath:
        open(outpath, 'w', encoding='utf-8').write(text)
        print('written', outpath, len(result), 'messages')
    else:
        print(text)


if __name__ == '__main__':
    main()
