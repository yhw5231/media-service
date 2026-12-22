"""Minimal Android binary XML (AXML) parser -> readable XML text."""
import struct, sys, io

def parse_string_pool(b, off):
    typ, hsize, size, scount, stcount, flags, sstart, sstyle = struct.unpack_from('<HHIIIIII', b, off)
    utf8 = bool(flags & (1 << 8))
    offsets = struct.unpack_from('<%dI' % scount, b, off + hsize)
    out = []
    base = off + sstart
    for o in offsets:
        p = base + o
        if utf8:
            # u16len then u8len
            n = b[p]; p += 1
            if n & 0x80:
                p += 1
            n2 = b[p]; p += 1
            if n2 & 0x80:
                n2 = ((n2 & 0x7f) << 8) | b[p]; p += 1
            out.append(b[p:p + n2].decode('utf-8', 'replace'))
        else:
            n = struct.unpack_from('<H', b, p)[0]; p += 2
            if n & 0x8000:
                n = ((n & 0x7fff) << 16) | struct.unpack_from('<H', b, p)[0]; p += 2
            out.append(b[p:p + n * 2].decode('utf-16-le', 'replace'))
    return out

def parse(b):
    typ, hsize, size = struct.unpack_from('<HHI', b, 0)
    assert typ == 0x0003, 'not axml'
    strings = []
    resmap = []
    out = io.StringIO()
    pos = hsize
    depth = 0
    while pos < len(b):
        ctyp, chsize, csize = struct.unpack_from('<HHI', b, pos)
        if csize <= 0:
            break
        if ctyp == 0x0001:  # string pool
            strings = parse_string_pool(b, pos)
        elif ctyp == 0x0180:  # resource map
            n = (csize - chsize) // 4
            resmap = list(struct.unpack_from('<%dI' % n, b, pos + chsize))
        elif ctyp == 0x0102:  # START_TAG
            ns, name, astart, asize, acount, ididx, clsid, styidx = struct.unpack_from('<IIHHHHHH', b, pos + 16)
            tag = strings[name]
            attrs = []
            for i in range(acount):
                a = pos + 16 + astart + i * asize
                ans, aname, araw, atype, adata = struct.unpack_from('<IIIHB', b, a)
                # 3 padding bytes then data
                adata = struct.unpack_from('<I', b, a + 16)[0]
                nm = strings[aname]
                if araw != 0xFFFFFFFF and araw < len(strings):
                    val = strings[araw]
                elif atype == 0x03:
                    val = strings[adata] if adata < len(strings) else str(adata)
                elif atype == 0x12:
                    val = 'true' if adata else 'false'
                else:
                    val = str(adata)
                attrs.append((nm, val))
            out.write('  ' * depth + '<' + tag + ''.join(' %s="%s"' % (k, v.replace('"', '&quot;')) for k, v in attrs) + '>\n')
            depth += 1
        elif ctyp == 0x0103:  # END_TAG
            ns, name = struct.unpack_from('<II', b, pos + 16)
            depth -= 1
            out.write('  ' * max(depth, 0) + '</' + strings[name] + '>\n')
        pos += csize
    return out.getvalue()

if __name__ == '__main__':
    data = open(sys.argv[1], 'rb').read()
    txt = parse(data)
    open(sys.argv[2], 'w', encoding='utf-8').write(txt)
    print('written', len(txt))
