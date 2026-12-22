import re,sys
p=sys.argv[1]
lines=open(p,encoding='utf-8',errors='replace').read().split('\n')
consts={}; pending=None; res={}
for l in lines:
    s=l.strip()
    m=re.search(r'^const/(?:4|16) (\w+), (0x[0-9a-fA-F]+|-?\d+)$', s)
    if m:
        consts[m.group(1)]=int(m.group(2),0); continue
    m=re.search(r'const-string(?:/jumbo)? (\w+), "([^"]+)"', s)
    if m:
        pending=(m.group(1), m.group(2)); continue
    m=re.search(r'invoke-direct \{([^}]*)\}, L[\w/\$]+;-><init>\(Ljava/lang/String;I', s)
    if m and pending:
        regs=[r.strip() for r in m.group(1).split(',')]
        if len(regs)>=3 and regs[1]==pending[0]:
            val=consts.get(regs[2])
            if val is not None and pending[1] not in res: res[pending[1]]=val
        pending=None
for k,v in sorted(res.items(), key=lambda kv: kv[1]): print(f'{v}: {k}')
