import re, collections, json
# 汇总字符串索引里所有视频相关端点
rx_trpc = re.compile(r'/(trpc\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+/[A-Za-z0-9_]+)')
rx_url  = re.compile(r'https?://[A-Za-z0-9._\-]+(?:/[^\s"\'<>,;]*)?')
trpc = collections.Counter(); urls = collections.Counter()
dex = '?'; dexof = {}
with open(r'D:\NET\ai\media-service\temp\dumps\tools\phone_strings.txt', encoding='utf-8', errors='replace') as f:
    for line in f:
        line=line.rstrip('\n')
        if line.startswith('#### '):
            dex = line[5:-4]; continue
        for m in rx_trpc.finditer(line):
            trpc[m.group(1)] += 1
            dexof.setdefault(m.group(1), set()).add(dex)
        if 'video.qq.com' in line or 'qq.com' in line:
            for m in rx_url.finditer(line):
                u = m.group(0)
                if re.search(r'(vv|vv6|bkvv6|testvv|prevv|pbaccess|dm|node|info|appcfg|v)\.video\.qq\.com|v\.qq\.com|vurl', u):
                    urls[u.split('?')[0]] += 1
print('unique trpc:', len(trpc))
print('unique urls:', len(urls))
json.dump({'trpc':{k:[v,sorted(dexof[k])] for k,v in trpc.items()},
           'urls':dict(urls)}, open(r'D:\NET\ai\media-service\tools\_endpoints.json','w'), ensure_ascii=False, indent=1)
print('written tools/_endpoints.json')
