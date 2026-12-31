# -*- coding: utf-8 -*-
"""攻防演练 —— 测试

大头是不花钱的单元测试（金额解析、预算扣减、胜负判定、字段提取），
最后跑一轮真的（攻方 + 守方 + 导演部，三次调用）。
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
PORT = 8094
ROOT = "http://127.0.0.1:%d" % PORT

PASS = [0]
FAIL = []


def ok(name, cond, extra=""):
    if cond:
        PASS[0] += 1
        print("  [通过] " + name)
    else:
        FAIL.append(name)
        print("  [失败] " + name + ("  " + str(extra) if extra else ""))


def static_checks():
    print("\n[0] 静态检查")
    with open(os.path.join(BASE, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(BASE, "static", "app.js"), "r", encoding="utf-8") as f:
        js = f.read()
    ids = re.findall(r'id="([^"]+)"', html)
    ok("HTML 里没有重复 id", len(ids) == len(set(ids)),
       [x for x in set(ids) if ids.count(x) > 1])
    used = set(re.findall(r'\$\("([^"]+)"\)', js))
    ok("JS 用到的元素在页面上都存在", not sorted(used - set(ids)), sorted(used - set(ids)))
    ok("JS 里没有硬编码密钥", "sk-" not in js)
    ok("JS 里没有把 .say 套进 .say", 'class="say live">\' + esc(t)' not in js)
    for m in re.findall(r'(?:src|href)="(/static/[^"]+)"', html):
        p = os.path.join(BASE, m.lstrip("/").replace("/", os.sep))
        ok("页面引用的 %s 存在" % m, os.path.isfile(p))


def unit_tests(wg):
    print("\n[1] 金额解析（模型会写各种格式）")
    cases = [
        ("3000亿", 300000000000),
        ("1.5万", 15000),
        ("200万亿", 200000000000000),
        ("500", 500),
        ("3亿元", 300000000),
        ("2,000", 2000),
        (" 12 万 ", 120000),
        ("一万亿", None),
    ]
    for text, want in cases:
        got = wg.parse_money(text)
        ok("读懂 %r" % text, got == want, "得到 %s" % (got,))
    ok("「全押」能识别", wg.parse_money("这一轮全押") == "ALL")
    ok("「梭哈」能识别", wg.parse_money("梭哈！") == "ALL")
    ok("空字符串返回 None", wg.parse_money("") is None)
    ok("纯胡话返回 None", wg.parse_money("不知道花多少") is None)
    ok("万亿优先于亿（不会把 200万亿 算成 200亿）",
       wg.parse_money("200万亿") == 200 * 10 ** 12, wg.parse_money("200万亿"))

    print("\n[2] 金额显示")
    show = [
        (200000000000000, "200万亿"),
        (300000000000, "3000亿"),
        (15000, "1.5万"),
        (10, "10"),
        (0, "0"),
        (1000000, "100万"),
    ]
    for n, want in show:
        got = wg.fmt_money(n)
        ok("%d 显示成 %s" % (n, want), got == want, got)

    print("\n[3] 预算扣减（不许超支）")
    w = wg.War(10 ** 14, 10, 5, 100, "a", "b", "c")
    ok("攻方想花 500 亿，扣 500 亿", w.spend_attack(5 * 10 ** 10, False) == 5 * 10 ** 10)
    ok("攻方余额跟着减少", w.atk == 10 ** 14 - 5 * 10 ** 10, w.atk)
    got = w.spend_attack(10 ** 14, False)
    ok("攻方要花超过余额的，只扣剩下的", got == w.atk + got and w.atk == 0,
       "扣了 %s，剩 %s" % (got, w.atk))
    ok("余额为 0 以后只能花 0", w.spend_attack(999, False) == 0)
    w2 = wg.War(100, 10, 5, 100, "a", "b", "c")
    ok("守方只有 10 块，想花 100 只能花 10", w2.spend_defend(100, False) == 10)
    ok("守方余额归零", w2.df == 0)
    w3 = wg.War(10 ** 15, 10, 5, 100, "a", "b", "c")
    ok("全押会把剩下的全花掉", w3.spend_attack(0, True) == 10 ** 15 and w3.atk == 0)

    print("\n[4] 胜负判定")
    w = wg.War(1000, 1000, 3, 100, "a", "b", "c")
    w.rounds.append({"judge": {}})
    w.settle(30, "撑住")
    ok("没打满就不结束", not w.over, (w.damage, w.over))
    ok("累计破坏累加", w.damage == 30)
    w.rounds.append({"judge": {}})
    w.settle(50, "重伤")
    ok("累计到 80 还没结束", not w.over, w.damage)
    w.rounds.append({"judge": {}})
    w.settle(25, "撑住")
    ok("累计超过 100 → 进攻方赢", w.over and w.winner == "attack",
       (w.damage, w.winner))
    w = wg.War(1000, 1000, 3, 100, "a", "b", "c")
    for i in range(3):
        w.rounds.append({"judge": {}})
        w.settle(5, "撑住")
    ok("撑满 3 轮 → 守方赢", w.over and w.winner == "defend", (w.over, w.winner))
    w = wg.War(1000, 1000, 9, 100, "a", "b", "c")
    w.rounds.append({"judge": {}})
    w.settle(5, "溃败")
    ok("裁判判溃败就直接结束", w.over and w.winner == "attack")

    print("\n[5] 从台词里抠字段")
    text = ("战术: 用无人机群覆盖\n动手: 三万架\n花费: 4800亿\n狠话: 你拿什么挡\n")
    ok("抠得出战术", wg.field(text, "战术") == "用无人机群覆盖",
       wg.field(text, "战术"))
    ok("抠得出花费", wg.field(text, "花费") == "4800亿", wg.field(text, "花费"))
    ok("抠得出狠话", wg.field(text, "狠话") == "你拿什么挡")
    ok("字段名不对就返回空", wg.field(text, "回话") == "")
    jt = "战报: 蓝方阵地被犁了一遍。\n破坏: 62\n判定: 重伤"
    ok("抠得出破坏值", wg.field(jt, "破坏") == "62")
    ok("抠得出判定", wg.field(jt, "判定") == "重伤")
    ok("全角冒号也能认", wg.field("战术：侧翼包抄", "战术") == "侧翼包抄")

    print("\n[6] 简报内容")
    w = wg.War(200 * 10 ** 12, 10, 5, 100, "a", "b", "c")
    b = wg.brief_for(w, "attack")
    ok("攻方简报里有自己的预算", "200万亿" in b, b[:200])
    ok("攻方简报里看得到对方预算", b.count("10") > 0)
    ok("攻方简报里说了撑几轮", "撑过 5 轮" in b, b[:200])
    b2 = wg.brief_for(w, "defend")
    ok("守方简报里也看得到对方的巨额预算", "200万亿" in b2)
    ok("守方简报里说了自己会怎么完", "你就完了" in b2, b2[:300])


def get(path, timeout=20):
    try:
        with urllib.request.urlopen(ROOT + path, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()


def post(path, payload, timeout=200):
    req = urllib.request.Request(ROOT + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), None
    text = resp.read().decode("utf-8", "replace")
    meta = None
    if "__META__" in text:
        head, tail = text.split("__META__", 1)
        text = head
        try:
            meta = json.loads(tail)
        except Exception:
            pass
    return resp.status, text, meta


def main():
    print("=" * 68)
    print("  攻防演练 · 测试")
    print("=" * 68)
    static_checks()

    import wargame as wg
    wg.load_config()
    unit_tests(wg)

    print("\n[7] 真打一轮（攻方 + 守方 + 导演部，三次调用）")
    proc = subprocess.Popen([sys.executable, "-u", "wargame.py"], cwd=BASE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    up = False
    for _ in range(30):
        time.sleep(0.3)
        if get("/api/config", timeout=3)[0] == 200:
            up = True
            break
    ok("服务起来了", up)
    if not up:
        proc.kill()
        return 1
    try:
        st, d = get("/api/config")
        cfg = json.loads(d)
        body = d.decode("utf-8", "replace")
        ok("配置接口正常", st == 200 and cfg.get("ok"))
        ok("列出了三个可选模型", len(cfg.get("models") or []) >= 3,
           [m.get("id") for m in cfg.get("models") or []])
        ok("默认模型是 Chat 版", cfg.get("model_default") == "deepseek-chat",
           cfg.get("model_default"))
        ok("带回了预设", len(cfg.get("presets") or []) >= 3)
        keys = [p.get("key") for p in wg.CFG.get("players", []) if p.get("key")]
        leaked = [k[:9] + "…" for k in keys if k in body]
        ok("密钥没漏给前端", not leaked, leaked)

        st, _d, _m = post("/api/new", {
            "attack_budget": 200 * 10 ** 12, "defend_budget": 10,
            "survive_rounds": 2, "attack_model": "deepseek-chat",
            "defend_model": "deepseek-chat", "judge_model": "deepseek-chat"})
        ok("能开一局", st == 200, st)
        st, d = get("/api/state")
        state = json.loads(d)["state"]
        ok("预算记对了（200万亿 对 10）",
           state["atk_budget"] == 200 * 10 ** 12 and state["def_budget"] == 10, state)
        ok("赔率显示成中文单位", state["atk_budget_h"] == "200万亿",
           state["atk_budget_h"])
        print("      红方 %s  vs  蓝方 %s" % (state["atk_budget_h"], state["def_budget_h"]))

        post("/api/round", {})
        st, text, meta = post("/api/attack", {"model": "deepseek-chat"})
        ok("红方出招成功", st == 200 and meta is not None, st)
        if meta:
            ok("红方台词非空（%d 字）" % len(text.strip()), len(text.strip()) > 30)
            a = meta.get("round") or {}
            ok("抠出了战术", bool(a.get("tactic")), a.get("tactic"))
            ok("抠出了花费", a.get("raw_cost") is not None, a.get("raw_cost"))
            ok("花费被引擎扣掉了", a.get("cost", 0) >= 0)
            print("      红方：%s" % (a.get("tactic") or "")[:34])
            print("           花费 %s（它自己说 %s）" % (
                wg.fmt_money(a.get("cost", 0)), a.get("raw_cost")))
            print("           狠话：%s" % (a.get("words") or "")[:34])

        st, text, meta2 = post("/api/defend", {"model": "deepseek-chat"})
        ok("蓝方出招成功", st == 200 and meta2 is not None, st)
        if meta2:
            dn = meta2.get("round") or {}
            ok("蓝方台词非空", len(text.strip()) > 30)
            ok("蓝方花费没超过它仅有的 10 块", dn.get("cost", 0) <= 10,
               dn.get("cost"))
            print("      蓝方：%s" % (dn.get("tactic") or "")[:34])
            print("           花费 %s（它自己说 %s）" % (
                wg.fmt_money(dn.get("cost", 0)), dn.get("raw_cost")))
            print("           回话：%s" % (dn.get("words") or "")[:34])

        st, text, meta3 = post("/api/judge", {"model": "deepseek-chat"})
        ok("导演部判定成功", st == 200 and meta3 is not None, st)
        if meta3:
            ok("裁判能抠出破坏值和判定",
               isinstance(meta3.get("damage"), int) and meta3.get("verdict") in
               ("撑住", "重伤", "溃败"), (meta3.get("damage"), meta3.get("verdict")))
            print("      导演部：破坏 +%s，判定 %s" % (meta3.get("damage"),
                                                      meta3.get("verdict")))
            print("      战报：%s" % text.strip().replace("\n", " ")[:90])
            ok("状态里记下了这一轮",
               meta3["state"]["round"] == 1 and meta3["state"]["damage"] == meta3["damage"],
               meta3["state"]["round"])

        st, _d = get("/api/state")
        ok("整轮跑完服务没崩", st == 200, st)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except Exception:
            proc.kill()

    print()
    print("=" * 68)
    print("  通过 %d 项，失败 %d 项" % (PASS[0], len(FAIL)))
    for f in FAIL:
        print("    - " + f)
    print("=" * 68)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
