import struct,os,json
def uleb(b,p):
    r=0;s=0
    while True:
        x=b[p];p+=1;r|=(x&0x7f)<<s
        if x<0x80: return r,p
        s+=7
def read_mutf8(b,p):
    n,p=uleb(b,p)
    e=b.index(b'\x00',p)
    raw=b[p:e]
    out=[];i=0
    while i<len(raw):
        c=raw[i]
        if c<0x80: out.append(chr(c)); i+=1
        elif c&0xe0==0xc0: out.append(chr(((c&0x1f)<<6)|(raw[i+1]&0x3f))); i+=2
        elif c&0xf0==0xe0: out.append(chr(((c&0x0f)<<12)|((raw[i+1]&0x3f)<<6)|(raw[i+2]&0x3f))); i+=3
        else: i+=1
    return ''.join(out)
d=r'D:\NET\ai\media-service\_extract'
def key(x):
    n=''.join(ch for ch in x if ch.isdigit())
    return (0,int(n)) if n else (1,0)
m={}
for f in sorted([f for f in os.listdir(d) if f.endswith('.dex')], key=key):
    b=open(os.path.join(d,f),'rb').read()
    scnt,soff=struct.unpack_from('<II',b,56)
    tcnt,toff=struct.unpack_from('<II',b,64)
    ccnt,coff=struct.unpack_from('<II',b,96)
    sids=struct.unpack_from('<%dI'%scnt,b,soff)
    tids=struct.unpack_from('<%dI'%tcnt,b,toff)
    classes=[]
    for i in range(ccnt):
        cidx=struct.unpack_from('<I',b,coff+i*32)[0]
        try: classes.append(read_mutf8(b,sids[tids[cidx]]))
        except Exception: pass
    m[f]=classes
json.dump(m,open(r'D:\NET\ai\media-service\temp\dumps\tools\classmap.json','w'),ensure_ascii=False)
print({k:len(v) for k,v in m.items()})
