"""腾讯视频「视频接口」最小客户端参考实现 —— 只依赖标准库。

对应文档：docs/41_视频接口全集与客户端重写指南.md

四个动作，全部使用本仓库已实测可用的公开接口（匿名，无需登录）：

    python tools/miniclient.py search 庆余年            # 搜索 → vid/cid/标题/封面
    python tools/miniclient.py detail mzc002002kqssyu   # cid → 专辑信息 + 全部分集 vid
    python tools/miniclient.py play   q4100dpkd26       # vid → 各清晰度直链
    python tools/miniclient.py home                     # 频道首页（MVL，见文档「未确认」说明）

设计原则：
1. **只用实测过的最小参数集**，不猜字段；
2. 每个接口的返回都归一化成同一套结构，方便上面套 UI；
3. 失败就如实抛错，不假装成功（`84/85/93` 这类错误码原样带出）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request

UA_WEB = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
          '(KHTML, like Gecko) Chrome/124.0 Safari/537.36')
UA_PHONE = ('Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/UQ1A) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36')

BASE_HEADERS = {
    'User-Agent': UA_WEB,
    'Origin': 'https://v.qq.com',
    'Referer': 'https://v.qq.com/',
    'Accept': 'application/json, text/plain, */*',
    'Accept-Language': 'zh-CN,zh;q=0.9',
}

SEARCH_URL = ('https://pbaccess.video.qq.com/trpc.videosearch.mobile_search'
              '.HttpMobileRecall/MbSearchHttp')
FLOAT_VINFO_URL = 'https://node.video.qq.com/x/api/float_vinfo2?cid=%s'
GETINFO_URL = 'https://vv.video.qq.com/getinfo'
CHECKTIME_URL = 'https://vv.video.qq.com/checktime?otype=json'
MVL_URL = ('https://pbaccess.video.qq.com/trpc.multi_vector_layout'
           '.mvl_controller.MVLPageService/getMVLPage')

# 频道号（smali: classes9/ona/adapter/o2.smali:45-151）
CHANNELS = {
    '100101': '首页', '100113': '电影', '100105': '电视剧', '100119': '综艺',
    '100109': '动漫', '100107': '纪录片', '100103': '少儿', '100150': '知识',
    '100173': '体育', '100176': '音乐', '100301': '游戏', '100302': '生活',
}


class ApiError(RuntimeError):
    def __init__(self, code, msg, raw=None):
        super().__init__(f'{code}: {msg}')
        self.code = code
        self.msg = msg
        self.raw = raw


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _open(url, data=None, headers=None, timeout=20):
    h = dict(BASE_HEADERS)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h,
                                 method='POST' if data is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def post_json(url, obj, headers=None):
    body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    h = {'Content-Type': 'application/json'}
    if headers:
        h.update(headers)
    return _open(url, body, h)


def get_text(url, headers=None):
    return _open(url, None, headers)


def _strip_tags(s):
    return re.sub(r'</?em>', '', str(s or '')).strip()


# ---------------------------------------------------------------------------
# 1) 搜索
# ---------------------------------------------------------------------------
def search(keyword, page=0, size=15, first_tab='0'):
    """关键词 → [{vid, cid, title, cover, desc, kind, url}]。

    实测：`{"query":..,"page_num":0,"page_size":10}` 即可；客户端实际还会带
    `filterValue/sceneId/featureList` 等（见 docs/41 §3），不带也能用。
    """
    body = {
        'query': keyword,
        'page_num': page,
        'page_size': size,
    }
    if first_tab and first_tab != '0':
        body['filterValue'] = str(first_tab)
    st, raw, _ = post_json(SEARCH_URL, body)
    if st != 200:
        raise ApiError(st, 'HTTP 状态异常', raw[:200])
    data = json.loads(raw.decode('utf-8'))
    root = data.get('data') or {}
    if root.get('errcode') not in (0, None):
        raise ApiError(root.get('errcode'), root.get('errmsg') or '搜索失败')
    nl = root.get('normalList') or {}
    items = []
    for it in nl.get('itemList') or []:
        doc = it.get('doc') or {}
        vi = it.get('videoInfo') or {}
        dtype = doc.get('dataType')
        vid = cid = ''
        if dtype == 1:
            vid = doc.get('id') or ''
            cid = (vi.get('videoDoc') or {}).get('cid') or ''
        else:
            cid = doc.get('id') or ''
            sites = vi.get('playSites') or []
            eps = (sites[0].get('episodeInfoList') if sites else None) or []
            if eps:
                vid = eps[0].get('id') or ''
        items.append({
            'vid': vid,
            'cid': cid,
            'title': _strip_tags(vi.get('title')),
            'cover': vi.get('imgUrl') or '',
            'desc': vi.get('descrip') or '',
            'kind': {1: 'video', 2: 'album', 3001: 'live'}.get(dtype, str(dtype)),
            'url': (vi.get('videoDoc') or {}).get('url') or '',
        })
    return {
        'total': nl.get('totalNum'),
        'has_more': bool(nl.get('moreBtn') or nl.get('hasNextPage')),
        'items': items,
        'filters': ((nl.get('filters') or {}).get('firstLine') or {}).get('filterValue') or [],
    }


# ---------------------------------------------------------------------------
# 2) 专辑详情（cid → 全部分集 vid）
# ---------------------------------------------------------------------------
def detail(cid):
    """cid → {title, cover, year, desc, episodes:[vid...], clips:[vid...]}。

    走 `node.video.qq.com/x/api/float_vinfo2`（实测 200，匿名可用）。
    """
    st, raw, _ = get_text(FLOAT_VINFO_URL % urllib.parse.quote(str(cid)))
    if st != 200:
        raise ApiError(st, 'HTTP 状态异常', raw[:200])
    data = json.loads(raw.decode('utf-8'))
    c = data.get('c') or {}
    if not c:
        raise ApiError('empty', '该 cid 没有专辑信息（可能是单视频，请直接用 vid 播放）')
    return {
        'cid': cid,
        'title': c.get('title') or '',
        'cover': c.get('pic') or '',
        'year': c.get('year') or '',
        'desc': c.get('description') or '',
        'type': c.get('type'),
        'column_id': c.get('column_id'),
        'episodes': list(c.get('video_ids') or []),
        'clips': list(c.get('clips_ids') or []),
        'tags': data.get('typ') or [],
        'actors': (data.get('nam') or [[]])[0] if data.get('nam') else [],
    }


# ---------------------------------------------------------------------------
# 3) 播放信息（vid → 直链）
# ---------------------------------------------------------------------------
def server_time():
    st, raw, _ = get_text(CHECKTIME_URL)
    if st != 200:
        return int(time.time())
    m = re.search(r'"t":(\d+)', raw.decode('utf-8', 'replace'))
    return int(m.group(1)) if m else int(time.time())


def play(vid, defn='shd', guid='a6a6dbd185d4342ba9387b414c91ce4b', tm=None):
    """vid → {vid, defn, playurl, br, size, duration, preview, free, formats[...]}。

    使用 **网页端匿名参数**（platform=101001 / sdtfrom=v1010 / defnpayver=1），
    实测可拿到 `s=o em=0`。手机端另有一套（platform=10303 / sdtfrom=v5000 /
    encryptVer=2.0 + cKey），见 docs/41 §5。
    """
    q = {
        'vids': vid,
        'platform': '101001',
        'sdtfrom': 'v1010',
        'defnpayver': '1',
        'otype': 'json',
        'defn': defn,
        'guid': guid,
        'tm': str(tm or server_time()),
        'charge': '0',
        'host': 'v.qq.com',
    }
    url = GETINFO_URL + '?' + urllib.parse.urlencode(q)
    st, raw, _ = get_text(url)
    if st != 200:
        raise ApiError(st, 'HTTP 状态异常', raw[:200])
    text = raw.decode('utf-8', 'replace')
    m = re.search(r'QZOutputJson=(.*?);?\s*$', text, re.S)
    if not m:
        raise ApiError('parse', 'getinfo 响应不是 QZOutputJson 格式', text[:200])
    js = json.loads(m.group(1))
    if js.get('s') != 'o' or int(js.get('em') or 0) != 0:
        raise ApiError(js.get('em'), js.get('msg') or '取流失败', js)
    vi = ((js.get('vl') or {}).get('vi') or [{}])[0]
    ul = ((vi.get('ul') or {}).get('ui') or [{}])[0]
    fn, fvkey = vi.get('fn') or '', vi.get('fvkey') or ''
    host = (ul.get('url') or '').rstrip('/')
    playurl = f'{host}/{fn}?vkey={fvkey}&br={vi.get("br", "")}&fmt={defn}&sdtfrom=v1010'
    ladder = []
    for fi in ((js.get('fl') or {}).get('fi') or []):
        ladder.append({
            'defn': fi.get('name'), 'br': fi.get('br'), 'resolution': fi.get('resolution'),
            'cname': _strip_tags(fi.get('cname')), 'sb': fi.get('sb'),
            'width': fi.get('width'), 'height': fi.get('height'),
        })
    td, preview = vi.get('td'), vi.get('preview')
    return {
        'vid': vi.get('vid') or vid,
        'defn': defn,
        'playurl': playurl,
        'br': vi.get('br'),
        'size': vi.get('fs'),
        'duration': td,
        'preview': preview,
        'free': bool(td and preview is not None and preview >= td),
        'exem': js.get('exem'),
        'formats': ladder,
    }


# ---------------------------------------------------------------------------
# 4) 频道首页（MVL）
# ---------------------------------------------------------------------------
def home(channel_id='100113', page_type='channel', extra=None):
    """频道首页：POST 明文 protobuf 到 MVLPageService/getMVLPage。

    ⚠ 本函数只做「编码 + 发送 + 原样返回」，**不解包 PageResponse**：
    截至 docs/41 的实测，pbaccess 网关能解码请求但业务层返回
    `trpc-func-ret=118999020/118999031`（缺平台态，见文档 §2.6）。
    这里保留可运行的编码器，便于后续补齐参数后直接复用。
    """
    params = {'page_id': str(channel_id), 'page_type': page_type, 'ztid': str(channel_id),
              'load_type': '0'}
    if extra:
        params.update({k: str(v) for k, v in extra.items()})
    body = _pb_map(1, params)
    st, raw, hdrs = _open(MVL_URL, body, {'Content-Type': 'application/pb'})
    return {
        'status': st,
        'trpc_func_ret': hdrs.get('trpc-func-ret'),
        'trans_info': hdrs.get('trpc-trans-info'),
        'body_len': len(raw),
        'body_head': raw[:80].hex(),
    }


def _pb_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def _pb_tag(field, wt):
    return _pb_varint((field << 3) | wt)


def _pb_bytes(field, data):
    return _pb_tag(field, 2) + _pb_varint(len(data)) + data


def _pb_map(field, d):
    out = b''
    for k, v in d.items():
        entry = _pb_bytes(1, str(k).encode()) + _pb_bytes(2, str(v).encode())
        out += _pb_bytes(field, entry)
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print(obj):
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    sys.stdout.buffer.write(text.encode('utf-8') + b'\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description='腾讯视频视频接口最小客户端')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('search'); p.add_argument('keyword'); p.add_argument('--page', type=int, default=0)
    p = sub.add_parser('detail'); p.add_argument('cid')
    p = sub.add_parser('play'); p.add_argument('vid'); p.add_argument('--defn', default='shd')
    p = sub.add_parser('home'); p.add_argument('--channel', default='100113')
    a = ap.parse_args(argv)

    try:
        if a.cmd == 'search':
            _print(search(a.keyword, page=a.page))
        elif a.cmd == 'detail':
            _print(detail(a.cid))
        elif a.cmd == 'play':
            _print(play(a.vid, defn=a.defn))
        elif a.cmd == 'home':
            _print(home(a.channel))
    except ApiError as e:
        _print({'error': str(e), 'code': e.code})
        return 2
    return 0


if __name__ == '__main__':
    import urllib.parse  # noqa: F401  (供 detail/search 使用)
    sys.exit(main())
