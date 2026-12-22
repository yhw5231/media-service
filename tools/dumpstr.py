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
        elif c&0xe0==0xc0:
            out.append(chr(((c&0x1f)<<6)|(raw[i+1]&0x3f))); i+=2
        elif c&0xf0==0xe0:
            out.append(chr(((c&0x0f)<<12)|((raw[i+1]&0x3f)<<6)|(raw[i+2]&0x3f))); i+=3
        else: i+=1
    return ''.join(out)
def strings(path):
    b=open(path,'rb').read()
    cnt,off=struct.unpack_from('<II',b,56)
    ids=struct.unpack_from('<%dI'%cnt,b,off)
    res=[]
    for o in ids:
        try: res.append(read_mutf8(b,o))
        except Exception: res.append('')
    return res
d=r'D:\NET\ai\media-service\_extract'
def key(x):
    n=''.join(ch for ch in x if ch.isdigit())
    return (0,int(n)) if n else (1,0)
out=open(r'D:\NET\ai\media-service\tools\allstrings.txt','w',encoding='utf-8',errors='backslashreplace')
counts={}
for f in sorted([f for f in os.listdir(d) if f.endswith('.dex')], key=key):
    s=strings(os.path.join(d,f)); counts[f]=len(s)
    out.write('#### '+f+'\n')
    for x in s: out.write(x.replace('\n','\\n')+'\n')
out.close()
print(counts)
