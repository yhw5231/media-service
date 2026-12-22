"""cKey 判定器（oracle）—— 用腾讯视频 getvinfo 服务端当"密码学校验器"。

=====================================================================================
它为什么有用
=====================================================================================
`getvinfo` 在 `encryptVer` 存在时会走"加密请求"分支，于是 `em/exem` 这两个码
就成了 cKey 的**判定信号**（实测差分，见 docs/19_ckey_qimei复刻.md §2）：

    em=85 exem=-3     cKey 通过服务端密码学校验（本工具判 PASS）
    em=85 exem=-12    cKey 解不开 / 被拒（长度、前缀、密钥、base64 任一错都会这样）
    em=85 exem=-16    cKey 能解开，但里面绑的 vid 与请求 vid 不一致
    em=85 exem=-5     cKey 内某个整型字段越界 / 版本对不上
    em=85 exem=-4     cKey 可解密、vid 比对通过，但最后一层（MAC/尾校验）不过
    em=93 exem=2      带了 encryptVer 但完全没给 cKey
    em=85 exem=-100   请求缺 encryptVer（getvinfo 下 encryptVer 是必需的）
    em=61.x           业务层：vid 不存在 / 格式不对（ckey 本身未被判负）
    em=0              s=o 成功

所以：**只要 verify() 返回 PASS，就说明 ckey 的算法、密钥、padding、base64、
platform 绑定全部正确**，不需要拿到播放地址，也不需要真机。

=====================================================================================
用法
=====================================================================================
    from tools.ckey_oracle import verify, self_test

    r = verify(my_ckey, platform="10303", vid="o00469d6jyd")
    r["verdict"]   # 'PASS' | 'REJECT' | 'BIZ' | 'NOCKEY' | 'PASSTHRU'
    r["em"], r["exem"], r["code"]     # 原始码

    python tools/ckey_oracle.py --verify "<ckey>" --platform 10303
    python tools/ckey_oracle.py --self-test

自检四条（对应验收要求）
------------------------
    原样（已知可用的真实 ckey） -> PASS
    末位篡改 1 位               -> REJECT
    前缀 --01 -> --02           -> REJECT
    空串                        -> REJECT

"已知可用的真实 ckey"没有硬编码在仓库里（真实样本只有 1130 字符的一条，属于设备
数据）。请用以下任一方式提供，否则该条会显示 SKIP（其余三条照常判定）：
    * 环境变量 TV_CKEY_SAMPLE=<ckey>
    * 文件 _evidence/ckey_sample.txt（整行）

=====================================================================================
请求形态（这一条曾经坑过一轮）
=====================================================================================
`getvinfo` 是 **POST + form-urlencoded body**，不是 GET + query：
    vinfo/d/h.smali:2748  new TVKHttpRequest(HttpMethod.POST, url)
    vinfo/d/h.smali:2766  .a(o.b(paramMap, "UTF-8"))
    头部只有 4 个：User-Agent: qqlive / Accept-Encoding: gzip / Host / Cookie（可无）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any

import httpx

__all__ = ["verify", "self_test", "classify", "Verdict", "HOST", "HOST_INFO"]

HOST = "https://vv.video.qq.com/getvinfo"
HOST_INFO = "https://vv.video.qq.com/getinfo"

UA = "qqlive"

#: 真实样本 §3.1 的设备上下文（默认值，可用参数覆盖）
DEFAULT_VID = "o00469d6jyd"
DEFAULT_PLATFORM = "10303"
DEFAULT_GUID = "1e5d5104de19f19c5aece62a2bcc516c"
DEFAULT_QIMEI = "114878e90dc70df00d2dc6f310001d51ab18"
DEFAULT_APPVER = "9.04.80.32490"

#: 真实样本的完整 ckey（1130 字符）不硬编码；从下面两处读
SAMPLE_ENV = "TV_CKEY_SAMPLE"
SAMPLE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "temp", "evidence", "_evidence", "ckey_sample.txt")

EM_HINT = {
    "85.-3": "cKey 通过密码学校验（PASS）",
    "85.-4": "cKey 可解密、vid 对得上，但最后一层（MAC/尾校验）不过",
    "85.-5": "cKey 内整型字段越界 / 版本不匹配",
    "85.-12": "cKey 被拒（解不开 / 长度不对 / 前缀不对 / platform 不匹配）",
    "85.-16": "cKey 能解开，但内部 vid 与请求 vid 不一致",
    "85.-100": "请求缺 encryptVer",
    "93.2": "带了 encryptVer 但没给 cKey",
    "0.0": "成功",
}


class Verdict:
    PASS = "PASS"          # 85.-3   ckey 通过
    REJECT = "REJECT"      # 85.-12  被拒
    BIZ = "BIZ"            # 其它 em（业务层错误，ckey 未被判负）
    NOCKEY = "NOCKEY"      # 93.2 / -100 —— 请求本身没形成可判定条件
    NETFAIL = "NETFAIL"


def classify(em: Any, exem: Any, s: Any = None) -> tuple[str, str]:
    """把 (em, exem) 判成 (verdict, 说明)。规则见 docs/19 §2。"""
    try:
        e = int(str(em).split(".")[0]) if em is not None else None
        x = int(str(exem)) if exem is not None else None
    except Exception:
        e, x = None, None
    if e == 85:
        if x == -3:
            return Verdict.PASS, EM_HINT["85.-3"]
        if x == -12:
            return Verdict.REJECT, EM_HINT["85.-12"]
        if x == -16:
            return Verdict.REJECT, EM_HINT["85.-16"]
        if x == -5:
            return Verdict.REJECT, EM_HINT["85.-5"]
        if x == -4:
            return Verdict.BIZ, EM_HINT["85.-4"]
        if x == -100:
            return Verdict.NOCKEY, EM_HINT["85.-100"]
        return Verdict.BIZ, "em=85 exem=%s（未归类）" % exem
    if e == 93:
        return Verdict.NOCKEY, EM_HINT["93.2"]
    if e == 0:
        return Verdict.PASS, EM_HINT["0.0"]
    return Verdict.BIZ, "em=%s exem=%s（业务层，ckey 未被判负）" % (em, exem)


def _unwrap(text: str) -> dict:
    t = (text or "").strip()
    m = re.match(r"^QZOutputJson=(.*);?$", t, re.S)
    if m:
        t = m.group(1)
    body = t.rstrip().rstrip(";").strip()
    if body.startswith("<"):
        out: dict[str, Any] = {}
        for key in ("s", "em", "exem", "msg", "code"):
            mm = re.search(r"<%s>(.*?)</%s>" % (key, key), body, re.S)
            if mm:
                out[key] = mm.group(1)
        for k in ("em", "exem"):
            if k in out:
                try:
                    out[k] = int(out[k])
                except Exception:
                    pass
        return out
    try:
        return json.loads(body)
    except Exception:
        i = body.rfind("}")
        if i > 0:
            try:
                return json.loads(body[: i + 1])
            except Exception:
                pass
        return {"_raw": (text or "")[:400]}


def _params(vid: str, platform: str, encrypt_ver: str, ckey: str | None,
            guid: str, qimei: str, app_ver: str) -> dict:
    p = {
        "otype": "json", "vid": vid, "defn": "sd", "platform": str(platform),
        "sdtfrom": "v5000", "appVer": app_ver, "device": "33",
        "encryptVer": str(encrypt_ver), "guid": guid, "charge": "0",
        "defnswitch": "1", "retry": "0", "ipstack": "0", "newnettype": "1",
        "flowid": "1", "viptype": "0", "screeninfo": "1080x1920",
        "devicemodel": "ONEPLUS A5000", "osver": "9", "manufacturer": "OnePlus",
        "qimei": "abuserid=" + qimei if qimei else "",
        "abuserid": qimei,
    }
    if ckey:
        p["cKey"] = ckey
    return p


def verify(ckey: str | None, platform: str = DEFAULT_PLATFORM,
           vid: str = DEFAULT_VID, encrypt_ver: str = "4.2",
           *, guid: str = DEFAULT_GUID, qimei: str = DEFAULT_QIMEI,
           app_ver: str = DEFAULT_APPVER, timeout: float = 20.0,
           host: str = HOST) -> dict:
    """把一条 ckey 丢给 getvinfo，返回判定结果。

    参数
    ----
    ckey        : 待判定的 ckey（None/"" 表示"不带 cKey"的对照组）
    platform    : 必须与 ckey 生成时的 platform **完全一致**（差 1 就会被判 -12）
    vid         : 资源 id；ckey 里的 vid 与它不一致会得到 -16
    encrypt_ver : '4.2'（手机端 vinfo 用）/'5.1'
    其余        : 设备上下文，实测不影响 ckey 判定，但保持贴合真机

    返回
    ----
    {"verdict","em","exem","code","hint","s","http_status","ckey_len","raw"}
    """
    params = _params(vid, platform, encrypt_ver, ckey, guid, qimei, app_ver)
    headers = {"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "*/*",
               "Host": "vv.video.qq.com"}
    out: dict[str, Any] = {"verdict": Verdict.NETFAIL, "ckey_len": len(ckey or ""),
                           "platform": str(platform), "vid": vid,
                           "encrypt_ver": str(encrypt_ver)}
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as c:
            r = c.post(host, data=params, headers=headers)
    except Exception as ex:
        out.update({"error": "%s: %s" % (type(ex).__name__, ex)})
        return out
    raw = _unwrap(r.text)
    em, exem = raw.get("em"), raw.get("exem")
    verdict, hint = classify(em, exem, raw.get("s"))
    out.update({
        "verdict": verdict, "em": em, "exem": exem, "code": "%s.%s" % (em, exem),
        "s": raw.get("s"), "msg": raw.get("msg"), "hint": hint,
        "http_status": r.status_code, "raw": raw,
    })
    return out


# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------
def _load_sample() -> str | None:
    v = os.environ.get(SAMPLE_ENV, "").strip()
    if v:
        return v
    try:
        with open(SAMPLE_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("--"):
                    return line
    except Exception:
        pass
    return None


def _tamper_last(ck: str) -> str:
    """末位改 1 个字符（保持字符集合法，确保走的是密码学拒绝而不是格式拒绝）。"""
    last = ck[-1]
    new = "A" if last != "A" else "B"
    return ck[:-1] + new


def self_test(platform: str = DEFAULT_PLATFORM, vid: str = DEFAULT_VID,
              encrypt_ver: str = "4.2", verbose: bool = True) -> list[dict]:
    """四条自检：原样 PASS / 末位篡改 REJECT / 前缀改 REJECT / 空串 REJECT。

    没有真实样本时，"原样"一条记为 SKIP（不给假结论）。
    """
    sample = _load_sample()
    cases: list[tuple[str, str | None, str]] = []
    if sample:
        cases.append(("原样 ckey（应 PASS）", sample, Verdict.PASS))
        cases.append(("末位篡改（应 REJECT）", _tamper_last(sample), Verdict.REJECT))
        pre = "--02" + sample[4:]
        cases.append(("前缀 --01->--02（应 REJECT）", pre, Verdict.REJECT))
        cases.append(("空串（应 REJECT）", "", Verdict.REJECT))
    else:
        # 没有 P 样本时，仍然验证判定器对"被拒"的敏感性（这不需要 P 样本）
        cases.append(("原样 ckey（应 PASS）", None, "__SKIP__"))
        junk = "--01" + "A" * 1126
        cases.append(("末位篡改（应 REJECT）", junk[:-1] + "B", Verdict.REJECT))
        cases.append(("前缀 --01->--02（应 REJECT）", "--02" + junk[4:], Verdict.REJECT))
        cases.append(("空串（应 REJECT）", "", Verdict.REJECT))
    results = []
    if verbose:
        print("自检 platform=%s vid=%s encryptVer=%s" % (platform, vid, encrypt_ver))
        if not sample:
            print("  ⚠ 未提供真实样本（%s 或 %s），'原样'一条记为 SKIP；"
                  "其余三条用结构合法的假 ckey 验证判定器的拒绝能力。"
                  % (SAMPLE_ENV, SAMPLE_FILE))
    for name, ck, expect in cases:
        if expect == "__SKIP__":
            results.append({"case": name, "verdict": "SKIP", "expect": "PASS"})
            if verbose:
                print("  SKIP  %-34s (无真实样本)" % name)
            continue
        r = verify(ck, platform=platform, vid=vid, encrypt_ver=encrypt_ver)
        ok = (r["verdict"] == expect)
        results.append({"case": name, "verdict": r["verdict"], "expect": expect,
                        "ok": ok, "code": r.get("code"), "hint": r.get("hint")})
        if verbose:
            print("  %-5s %-34s -> %-7s code=%s  %s"
                  % ("OK" if ok else "FAIL", name, r["verdict"],
                     r.get("code"), r.get("hint", "")))
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="cKey 判定器（getvinfo oracle）")
    ap.add_argument("--verify", metavar="CKEY", help="要判定的 ckey")
    ap.add_argument("--self-test", action="store_true", help="跑四条自检")
    ap.add_argument("--platform", default=DEFAULT_PLATFORM)
    ap.add_argument("--vid", default=DEFAULT_VID)
    ap.add_argument("--encrypt-ver", default="4.2")
    ap.add_argument("--no-ckey", action="store_true", help="对照组：不带 cKey")
    args = ap.parse_args(argv)

    if args.self_test:
        rs = self_test(args.platform, args.vid, args.encrypt_ver)
        bad = [r for r in rs if r.get("ok") is False]
        return 1 if bad else 0
    if args.verify is not None or args.no_ckey:
        r = verify(None if args.no_ckey else args.verify, platform=args.platform,
                   vid=args.vid, encrypt_ver=args.encrypt_ver)
        print(json.dumps({k: v for k, v in r.items() if k != "raw"},
                         ensure_ascii=False, indent=1))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
