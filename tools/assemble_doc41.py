"""Assemble docs/41 from the lead-written parts and the subagent drafts.

Layout:
    _lead_41_head.md                 -> §0 + §1
    B1_home.md                       -> §2   (with an inserted §2.7 补充实测)
    B2_search.md                     -> §3
    B3_detail.md                     -> §4
    B4_play_danmu_misc.md            -> §5
    _lead_41_tail.md                 -> §6 + §7 + §8
    _appendix_endpoints.md           -> 附录 A
"""
import re

ROOT = r'D:\NET\ai\media-service\docs'
DRAFTS = ROOT + r'\_drafts'
OUT = ROOT + r'\41_视频接口全集与客户端重写指南.md'

# B1 §7/§8 需要后移一位，给插入的 §2.7 让位
B1_RENUM = {7: 8, 8: 9}

INSERT_AFTER_B1_SECTION = 6

INSERT_27 = """### 2.7 补充实测：`page_params` 怎么改都不变（写文档时新做）

§2.6 的缺口 1 说「静态无法证明服务端要哪几个键」。为确认这件事，写本文时做了**穷举式实测**，
结论很重要：**改 `page_params` 完全不影响错误码**，所以"再试几个键"这条路可以放弃。

固定 `POST /trpc.multi_vector_layout.mvl_controller.MVLPageService/getMVLPage`，
`Content-Type: application/pb`，body = `MVLPageRequest{1: page_params}`（map<string,string>）：

| # | `page_params` | `trpc-func-ret` |
|---|---|---|
| 1 | `page_id=channel_100113, page_type=channel` | `118999020` |
| 2 | `page_id=100113, page_type=channel` | `118999020` |
| 3 | `page_id=100113, page_type=channel, ztid=100113` | `118999020` |
| 4 | `#3 + load_type=0` | `118999020` |
| 5 | `#4 + is_page_visible=1, pgid='', page_from='', new_rank=1` | `118999020` |
| 6 | `page_id=100101, page_type=channel, ztid=100101, load_type=0`（首页 tab） | `118999020` |
| 7 | `page_id=default, page_type=firstpage` | `118999031` |
| 8 | **字段 5 `request_context` 塞 `platform=10303/sdtfrom=v5000/appid=101483`** | `118999020` |
| 9 | 字段 5 塞 `platform=101001/sdtfrom=v101001` | `118999020` |
| 10 | **query 注入** `?appid=101483&platform=101001&sdtfrom=v101001` | `118999020` |
| 11 | 换成 `Content-Type: application/json`，body `{"page_params":{...}}` | `118999020`（值相同） |
| 12 | 换成 **16 字节 TRPC 帧**（`trpc_frame.pack_request`，带 `trans_info.platform`） | HTTP 200 但 body = `{"ret":400,"msg":"server err"}` |

**判读**：

* `trpc-func-ret` 只随 `page_type` 变（`channel` → `118999020`，其它 → `118999031`），
  **与 `page_id` / `ztid` / `load_type` / `request_context` / query 完全无关**
  ⇒ 服务端在"看页面参数"之前就拒了，缺的是**平台态**（`trans-info` 里的 `platform`），
  而不是某个业务键。
* 这与 `docs/15` 的结论完全同构：`pbaccess.video.qq.com` 是**透明网关**
  （响应头 `trpc-trans-info` 回显 `service_name=trpc.access.video_access_http.http_transparent`），
  它会把客户端的 `trans-info` 丢掉再包一层转发，于是服务端只能看到"platform 缺失"。
  `docs/15` 里登录接口的同款报错是 `1100006 unknown platform: 0`。
* JSON 与明文 PB 都能被网关解码（同一个 `trpc-func-ret`，说明解码成功、业务拒绝）；
  TRPC 帧则直接被拒（`ret=400 server err`）⇒ **对 pbaccess 只能发明文 PB 或 JSON**。
* `PageRequest`（A 代，6 字段，`4=style_version`）与 `MVLPageRequest`（B 代，5 字段，`4=extra_data`）
  **不能混用**：往 `4` 号字段塞字符串会立刻得到 `{"ret":400,"msg":"server err"}`（解码失败），
  塞 varint 则被忽略。实测这一点正好反向证实了字段号还原是对的。

**因此 B 档（首页/频道瀑布流）的正解不是"再猜参数"，而是**：
① 找一个**非透明**的 TRPC 网关直连（帧已经能打，只缺目标地址 + `platform` 取值，见 `docs/15` §7）；
② 或者抓一次真机包，看 `trans-info`/`qqlive_head` 到底带了什么。

复现命令：

```powershell
python tools\\probe_mvl.py all        # 基线（PB / JSON / request_context）
python tools\\probe_listapi.py        # MVL vs PageServer vs PageService 三家对照
python tools\\probe_mvl3.py           # TRPC 帧（预期 ret=400）
python tools\\probe_mvl8.py           # 字段 5 / has_cache / query 注入对照
```

"""


def fix_inline_refs(line, chap, renum=None):
    """草稿里的 `§N.M` 指的是该草稿自己的第 N 节，拼章节号后才对得上。"""
    rn = renum or {}

    def rep(n):
        return rn.get(int(n), int(n))

    out = []
    i = 0
    for m in re.finditer(r'(docs/\d\d[\w]*\s*)?§(\d+)\.(\d+)', line):
        out.append(line[i:m.start()])
        if m.group(1):
            out.append(m.group(0))
        else:
            out.append(f'§{chap}.{rep(m.group(2))}.{m.group(3)}')
        i = m.end()
    out.append(line[i:])
    return ''.join(out)


def draft_subnums(lines):
    """草稿自己的 `### a.b` 编号集合（用于只改写"确实指自己"的 §a.b）。"""
    s = set()
    for line in lines:
        m = re.match(r'^### (\d+)\.(\d+)\s', line)
        if m:
            s.add((int(m.group(1)), int(m.group(2))))
    return s


def qualify_refs(lines, chap, subnums, renum=None):
    """把 `§a.b`（a.b 是本草稿真实存在的子节）改写为 `§chap.a.b`；已带 docs/NN 的不动。"""
    rn = renum or {}
    out = []
    for line in lines:
        res = []
        i = 0
        for m in re.finditer(r'§(\d+)\.(\d+)', line):
            before = line[max(0, m.start() - 32):m.start()]
            if 'docs/' in before or 'docs ' in before:
                continue
            a, b = int(m.group(1)), int(m.group(2))
            if (a, b) not in subnums:
                continue
            res.append((m.start(), m.end(), f'§{chap}.{rn.get(a, a)}.{b}'))
        if not res:
            out.append(line)
            continue
        buf = []
        for st, en, txt in res:
            buf.append(line[i:st])
            buf.append(txt)
            i = en
        buf.append(line[i:])
        out.append(''.join(buf))
    return out


def demote(lines, chap, renum=None):
    out = []
    for line in lines:
        m = re.match(r'^## (\d+)\.?\s+(.*)$', line)
        if m:
            n = int(m.group(1))
            n2 = (renum or {}).get(n, n)
            out.append(f'### {chap}.{n2} {m.group(2).strip()}')
            continue
        m = re.match(r'^## (附录.*)$', line)
        if m:
            out.append(f'### {m.group(1).strip()}')
            continue
        m = re.match(r'^### (\d+)\.(\d+)\s+(.*)$', line)
        if m:
            a = int(m.group(1))
            a2 = (renum or {}).get(a, a)
            out.append(f'#### {chap}.{a2}.{m.group(2)} {m.group(3).strip()}')
            continue
        if line.startswith('### '):
            out.append('#' + line)
            continue
        if line.startswith('#### '):
            out.append('#' + line)
            continue
        out.append(line)
    return out


def strip_h1(lines):
    out = list(lines)
    for i, line in enumerate(out):
        if line.startswith('# '):
            out[i] = ''
            break
    return out


def load(name):
    with open(f'{DRAFTS}\\{name}', encoding='utf-8') as f:
        return f.read().split('\n')


def split_at_section(lines, num):
    """Return (before, after) split just before '## <num>'."""
    for i, line in enumerate(lines):
        m = re.match(r'^## (\d+)\.?\s', line)
        if m and int(m.group(1)) == num:
            return lines[:i], lines[i:]
    raise SystemExit(f'section {num} not found')


parts = []
parts.append(load('_lead_41_head.md'))

def chapter(name, chap, renum=None):
    raw = strip_h1(load(name))
    sub = draft_subnums(raw)
    return qualify_refs(demote(raw, chap, renum), chap, sub, renum)


b1 = strip_h1(load('B1_home.md'))
b1_sub = draft_subnums(b1)
before, after = split_at_section(b1, INSERT_AFTER_B1_SECTION + 1)
parts.append(['## 2. 首页 / 页面框架 / 频道导航', ''])
parts.append(qualify_refs(demote(before, 2, B1_RENUM), 2, b1_sub, B1_RENUM))
parts.append(INSERT_27.split('\n'))
parts.append(qualify_refs(demote(after, 2, B1_RENUM), 2, b1_sub, B1_RENUM))

parts.append(['## 3. 搜索 / 联想 / 热搜 / 推荐流', ''])
parts.append(chapter('B2_search.md', 3))
parts.append(['## 4. 详情页 / 选集 / 封面 / 相关推荐', ''])
parts.append(chapter('B3_detail.md', 4))
parts.append(['## 5. 播放 / 弹幕 / 历史收藏 / 直播', ''])
parts.append(chapter('B4_play_danmu_misc.md', 5))
parts.append(load('_lead_41_tail.md'))

parts.append([
    '## 附录 A · 全量端点清单（手机版 9.04.90.32548）',
    '',
    '> 数据来源：`temp/dumps/tools/phone_strings.txt`（33 个 dex 的 `string_ids` 全量转储）→ `tools/collect_endpoints.py`',
    '> → `tools/_endpoints.json`。共 **530 条** `trpc.*` RPC 路径（下表按业务域分组），另有 120 个业务 URL。',
    '> `dex` 列 = 该字符串在哪些 dex 里出现（`classes7` 即 `classes7.dex`）。',
    '> 分组命中顺序：先匹配到的域优先，所以个别跨域 RPC（如 `universal_backend_service`）会落在「短视频/下载/缓存」。',
    '',
])
parts.append(load('_appendix_endpoints.md'))

# join, collapse >2 blank lines
text = '\n'.join('\n'.join(p) for p in parts)
text = re.sub(r'\n{4,}', '\n\n\n', text)
text = text.replace('\r\n', '\n')

# 与 §2.7 的实测对齐：修正 B1 对 118999020 的判读
REPLACEMENTS = [
    ('参数非法（`channel_` 前缀错，见 §2.2.2）',
     '**不是**参数非法：`page_id` 换成 `100113`、再加 `ztid/load_type/request_context` 都仍是 `118999020`（见 §2.7）'),
    ('| `page_id=default` + `page_type=firstpage` | pb | `118999031` | 页面/参数组合不合法 |',
     '| `page_id=default` + `page_type=firstpage` | pb | `118999031` | 只有改 `page_type` 才会变码 ⇒ 服务端在参数校验之前就按 `page_type` 分流 |'),
    ('> **状态**：草稿（可据此重写客户端）',
     '> **状态**：已定稿（可据此重写客户端）'),
    ('（§6.5）', '（§4.6）'),
    ('#### 2.3.2 ~ 3.9 其余接口',
     '#### 2.3.2 其余接口（getMVLCard / getNaviPage / GetPage / linglong / AppNav 等）'),
    ('#### 4.7.6 分享 / 7.7 片单', '#### 4.7.6 分享 / 分享海报 / 片单'),
]
for old, new in REPLACEMENTS:
    if old not in text:
        print('WARN replacement not found:', old[:60])
    text = text.replace(old, new)

with open(OUT, 'w', encoding='utf-8') as f:
    f.write(text)
print('written', OUT)
print('lines', text.count('\n') + 1)
print('h2', text.count('\n## '), 'h3', text.count('\n### '), 'h4', text.count('\n#### '))

