import json, sys, urllib.request
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36'
H={'User-Agent':UA,'Origin':'https://v.qq.com','Referer':'https://v.qq.com/'}
def get(u):
    r=urllib.request.Request(u,headers=H)
    with urllib.request.urlopen(r,timeout=25) as f: return f.read()
u1='https://node.video.qq.com/x/api/float_vinfo2?cid=mzc002002kqssyu'
b1=get(u1); open(r'tools\_sample_float_vinfo2.json','wb').write(b1)
u2=('https://vv.video.qq.com/getinfo?vids=q4100dpkd26&platform=101001&sdtfrom=v1010'
    '&defnpayver=1&otype=json&defn=shd&guid=a6a6dbd185d4342ba9387b414c91ce4b'
    '&tm=1795907286&charge=0&host=v.qq.com')
b2=get(u2); open(r'tools\_sample_getinfo.json','wb').write(b2)
d=json.loads(b1.decode('utf-8'))
c=d.get('c') or {}
print('float_vinfo2 keys:', list(d.keys()))
print('c keys:', list(c.keys())[:30])
print('title:', c.get('title'), '| year:', c.get('year'), '| video_ids:', len(c.get('video_ids') or []), '| clips:', len(c.get('clips_ids') or []))
print('first vids:', (c.get('video_ids') or [])[:3])
t=b2.decode('utf-8')
print('getinfo head:', t[:120])
