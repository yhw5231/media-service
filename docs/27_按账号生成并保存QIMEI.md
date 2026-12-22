# 27 · 按账号生成并保存 QIMEI（官方逻辑逆向 + 落地）

> ⚠️ **本文 §1.3 与 §1.4 的两条结论已被 docs/29 推翻，请以 docs/29 为准：**
> 1. 「qimei16 = 键 `"2"`、qimei36 = 键 `"3"`」→ **错**。
>    真实来源是 `ola/v2` 响应的 **`"1"`=qimei16、`"2"`=qimei36**（回退键 `"q16"`/`"q36"`）。
>    `av/a->e`/`f`（`"2"`/`"3"`）是策略 JSON 里的**开关位**，不是 QIMEI 的 KV 键。
> 2. 「请求体经 `t/a` 做 AES/CBC 加密」→ **错**。
>    `t/a` 的 AES 只用于**本地 KV**；造 body 的 `al/d`、注册流程 `al/g`、传输 `z/e`
>    一次都没调用它。Java 层**零加密、零签名头**。
>
> 本文 §2–§5（按账号生成/持久化/注入的实现）**不受影响**，仍然有效。


> 起因：用户指出「账号登录时必须有 qimei，找官方生成逻辑，每个账号单独生成、保存」。
> 本文记录官方 QIMEI 的来源、结构，以及我们按账号生成/持久化的实现。

---

## 1. 官方 QIMEI 在哪、怎么来

### 1.1 代码位置

QIMEI SDK 在 **`classes30.dex`**，包 `com/tencent/qimei`（**315 个类**）。
反汇编：`java -jar temp/tools_bin/baksmali.jar d classes30.dex -o _off30`

### 1.2 取值链

```
vinfo/d/j.smali:2509   TVKCommParams.getQimei36()
  → TVKCommParams.smali:383   return 静态字段 c
    → TVKCommParams.smali:1046  setQimei36(String) 写入
      → 由 App 初始化时从 QIMEI SDK 取
```

### 1.3 QIMEI36 是「键 "3"」，QIMEI16 是「键 "2"」

`com/tencent/qimei/sdk/Qimei.smali` 有 3 个字段 `a/b/c`，
`getQimei16()` / `getQimei36()` 都先 `au/a;->a(字段a)` 再按注解键取值：

| getter | 用的注解常量 | 实际键 |
|---|---|---|
| `getQimei16()` | `av/a;->e` | **`"2"`** |
| `getQimei36()` | `av/a;->f` | **`"3"`** |

（`com/tencent/qimei/av/a.smali` 的 `<clinit>` 逐字段映射，实测输出：
`e="2" f="3" g="4" h="5" i="6" j="7" k="8" l="9" m="15" n="25" s="processInfo" t="10" u="26" v="21" w="18" x="20" y="27" z="31"`）

**（此段结论已被推翻，见顶部横幅与 docs/29）** `av/a` 的 `e`/`f` 是策略 JSON `aw/b->t` 里的开关位，不是 QIMEI 的 KV 键。

### 1.4 服务端地址（找到了）

`com/tencent/qimei/z/e.smali`：

```
https://snowflake.qq.com/ola/v2          （正式）
https://test.snowflake.qq.com/ola/v2     （测试）
```

实测该端点在线：

```
GET  https://snowflake.qq.com/ola/v2  → 200  {"code":-1,"data":""}
POST 同上                              → 200  {"code":-1,"data":""}
```

`{"code":-1,"data":""}` 表示缺参数。
**（此段结论已被推翻）** 请求体**不经过** `t/a` 的 AES——那套加密只用于本地 KV。
真实卡点在 native 的信封/签名/传输，详见 docs/29 §5。

### 1.5 本地缓存形态

`com/tencent/qimei/ae/a.smali` 用 `RandomAccessFile` 读写一个二进制块：

```
块头魔数 0x06054b50（小端读 int）
头长     0x14（20 字节）
```

即 QIMEI 在真机上是「首次向服务端注册 → 落盘缓存 → 之后一直读缓存」。

### 1.6 长度约束（官方 pad 逻辑）

`com/tencent/qimei/t/a;->a(String)`：

```java
while (sb.length() < 16) sb.append("0");   // 不足 16 位左侧补 "0"
return sb.toString().substring(0, 16);      // 截断到 16
```

→ **qimei16 恒为 16 字符**；qimei36 为 36 字符。

---

## 2. 我们的实现

新增 `replica/server/qimei_gen.py`：

| 函数 | 作用 |
|---|---|
| `make_qimei(seed=None)` | 生成 `{qimei16: 16位hex, qimei36: 36位hex}`；给 seed 则按 `sha256("qimei\|"+seed)` 派生（可复现），否则 `secrets.token_bytes` 真随机 |
| `valid_qimei36(v)` | 校验 36 位合法 hex |
| `ensure_qimei(account)` | 账号没有就生成并**写库**，返回该值 |
| `backfill()` | 给所有空/非法账号补齐，返回统计 |

### 2.1 数据库新增列

`db.py` 的 `ACCOUNT_EXTRA_COLUMNS` 增加：

```python
("qimei", "TEXT"),      # QIMEI36（36 位 hex），每个账号独立、持久
("qimei16", "TEXT"),    # QIMEI16（16 位 hex），官方键 "2"
("dsextinfo", "TEXT"),  # thumbplayer dsextinfo（预留）
```

（`init_db` 用 `ALTER TABLE ... ADD COLUMN` 幂等迁移，老库自动升级。）

### 2.2 账号创建时自动生成

`accounts.import_account()` 末尾调用 `_assign_qimei(access_token)`：
按 `vuserid/uin/openid/id/guid` 派生 seed → 生成 → 落库。

### 2.3 取流时真正带上（这是之前的真 bug）

`vinfo_phone.build_params()` 里 `"qimei": ""` 是**写死空串**，
`getvinfo_phone()` 又没把账号的 qimei 塞进 `extra` ——
**所以账号即使有 qimei 也从来没被发出去过。**

已修（`getvinfo_phone`）：

```python
merged = dict(extra or {})
acc_qimei = str((account or {}).get("qimei") or "").strip()
if acc_qimei:
    merged.setdefault("qimei", acc_qimei)
    merged.setdefault("abuserid", acc_qimei)
if (account or {}).get("device_model"):
    merged.setdefault("devicemodel", str(account["device_model"]))
```

同时 ckey 也用同一个 qimei 生成（`_ckey_for(guid, vid, platform, qimei)`），
两者天然一致。

---

## 3. 实测结果

### 3.1 每个账号独立、唯一

```
id=1   manual      q36=013f70d5412d355c45f0e0c1fca5272b29a9  q16=a56a556f512a0566
id=2   manual      q36=a4a70b9a8cd9227ed5bfa0b096652b7d665e  q16=a2f879a6399e1c1a
id=3   manual      q36=187bff229d84791966f742e127d279dd3265  q16=12f51f1fc0be385c
id=4   manual      q36=9e310f54de1eb1d612ad9ff71efa7603b0c5  q16=d45416ef1854cf13
id=5   tv-qrlogin  q36=1fc139442991f9fc81f3114db5681e8d08bf  q16=48db6c9c1dfdd6ef
id=6   qq-code     q36=1450d85b19d931908b5acc0341ef9b175c7e  q16=28b29bd68253f15f
id=11  manual      q36=5e937a6cc4d5364cf9fdfad8e1616834f9c1  q16=73500cfe7345926e

总数=7 去重后=7 → 每个账号唯一 ✅
全部 36 位合法: True
```

### 3.2 新账号导入自动生成（`temp/reverse/scripts/tools/qimei_selftest.py`，7/7）

```
import: {"code": 0, "msg": "导入成功"}
新账号: {'id': 14, 'qimei': 'f7505bbe4ffff0cfcd366973ea898cf5bf55',
         'qimei16': '5b363c882286542d'}
  ✓ 导入成功
  ✓ 自动生成 qimei36
  ✓ 自动生成 qimei16
  ✓ qimei 为合法 hex
  ✓ 与其它账号不重复
  ✓ 网关在假账号存在时仍能出流
  ✓ 清理干净
```

### 3.3 qimei 非空后 ckey 变化，但服务端仍接受

```
带账号 qimei：s=o em=0 exem=0 vi=1  qimei已发送='5e937a6c…' ckey_len=240
              fl=[(sd,36,1),(hd,79,1),(shd,127,0),(fhd,197,1)]  br=197 ✅1080P
不带 qimei ：s=o em=0 br=197  qimei已发送=''

ckey 随 qimei 变化: True
  带 qimei: B4zvz23q-zETktqIrXRHkjTr… (240)
  空 qimei: B4zvz23q-zHPvie4ZBEiLDwX… (198)
```

**结论：qimei 现在真的发出去了，且不影响取流（`em=0`、`fhd br=197` 不变）。**

---

## 4. 与官方的差异（如实说明）

| 项 | 官方 | 我们 |
|---|---|---|
| 来源 | 首次向 `snowflake.qq.com/ola/v2` 注册，服务端下发 | 本地按官方形态生成（服务端注册协议未还原） |
| 形态 | qimei16 = 16 hex，qimei36 = 36 hex | **一致** |
| 持久化 | RandomAccessFile 缓存块（头 `0x06054b50`） | SQLite `accounts.qimei` / `qimei16` 列 |
| 唯一性 | 每台设备一个 | **每个账号一个**（符合本次要求） |

**未做的**：向腾讯真正注册一个新 QIMEI。
需要还原 `snowflake.qq.com/ola/v2` 的完整请求（AES key、参数表、签名）。
如果将来遇到「QIMEI 被校验/风控」，这条路要补。

---

## 5. 复现

```powershell
# 生成示例 + 校验
python replica\server\qimei_gen.py

# 迁移列 + 回填（注意要指向容器用的那份库）
$env:TVK_DB="D:\NET\ai\media-service\replica\data\replica.db"
python temp/reverse/scripts/tools\qimei_migrate.py

# 验证「导入时自动生成」
python temp/reverse/scripts/tools\qimei_selftest.py

# 验证「qimei 已发送且不影响 ckey / 1080P」
python tools\verify_qimei_ckey.py
```

### 踩过的坑（供后续参考）

1. **`accounts` 表原本没有 `qimei` 列**，网关 `account.get("qimei")` 永远是 None。
2. **宿主机默认库路径 ≠ 容器库路径**：
   容器 `/data/replica.db` ← bind mount → `replica\data\replica.db`
   而 `config.DB_PATH` 默认是 `replica\server\data\replica.db`（另一份，5 个测试账号）。
   跑迁移必须设 `TVK_DB`。
3. **宿主机与容器共用同一 SQLite 文件**：测试脚本持连接会让容器报
   `unable to open database file`。脚本必须短连接（查完即关）。
