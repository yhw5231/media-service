"""Generate the endpoint appendix table for docs/41 from tools/_endpoints.json."""
import json
import re
from collections import defaultdict

SRC = r'D:\NET\ai\media-service\tools\_endpoints.json'
OUT = r'D:\NET\ai\media-service\docs\_drafts\_appendix_endpoints.md'

data = json.load(open(SRC, encoding='utf-8'))
trpc = data['trpc']
urls = data['urls']

# 归类：按 service 前缀的域
GROUPS = [
    ('首页 / 页面框架（MVL & 布局）', r'^(multi_vector_layout|vector_layout|linglong)\.'),
    ('导航 / 频道 / 信息流', r'^(navigation|channel|channel_kid|feeds|adapter_group)\.'),
    ('搜索 / 联想 / 热搜', r'^(videosearch|dot_platform)\.'),
    ('详情 / 媒资 / 专辑', r'^(video_media|video_detail|ventry|video_album_list|mid_video_proj|ip_asset)\.'),
    ('播放 / 鉴权 / 清晰度', r'^(pre_auth|vipvideo|definition_qualification|vsecurity|qqvideo_drm)\.'),
    ('弹幕 / 互动', r'^(barrage|msg_center|message|danmu)\.'),
    ('历史 / 收藏 / 关注', r'^(video_history|video_snsinfra|video_app_short_video|user_data)\.'),
    ('短视频 / 下载 / 缓存', r'^(universal_backend_service|video_shortinfra|video_shortinfra_mini_drama)\.'),
    ('直播', r'^(ilive|live_[a-z_]+|ten_video_live|tenvideolive|video_app_live|tencent_media_live)\.'),
    ('账号 / 登录 / 会员', r'^(video_ucenter|anywhere_door|kt_st_login|query_vipinfo|vipcontent|vip_[a-z_]+|vip|video_usercenter[a-z_]*)\.'),
    ('广告 / 商业化', r'^(business_[a-z_]+|reward_ad_ssp|flow_pool|promotion)\.'),
    ('其它（游戏 / 活动 / 上报）', r'.'),
]

def norm(path):
    return path if path.startswith('/') else '/' + path


buckets = defaultdict(list)
for path, (cnt, dexes) in sorted(trpc.items()):
    path = norm(path)
    svc = path.split('/')[1]
    if svc.startswith('trpc.'):
        svc = svc[5:]
    hit = None
    for title, pat in GROUPS:
        if re.match(pat, svc):
            hit = title
            break
    buckets[hit or '其它（游戏 / 活动 / 上报）'].append((path, cnt, dexes))

lines = []
lines.append('| # | RPC（`/service/method`） | dex | 出现次数 |')
lines.append('|---|---|---|---|')
n = 0
for title, pat in GROUPS:
    items = buckets.get(title) or []
    if not items:
        continue
    lines.append('')
    lines.append('### %s（%d 条）' % (title, len(items)))
    lines.append('')
    lines.append('| # | RPC（`/service/method`） | dex | 出现次数 |')
    lines.append('|---|---|---|---|')
    for path, cnt, dexes in items:
        n += 1
        lines.append('| %d | `%s` | %s | %d |' % (n, path, ','.join(d.split('.')[0] for d in dexes), cnt))

body = '\n'.join(lines)
open(OUT, 'w', encoding='utf-8').write(body)
print('endpoints:', n, '->', OUT)
print('urls:', len(urls))
