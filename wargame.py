# -*- coding: utf-8 -*-
"""
攻防演练 —— 两个模型拿各自的预算打一场演习

启动：python wargame.py
默认：http://127.0.0.1:8094

玩法：
  你给进攻方和防守方各填一个预算（可以填到荒谬，比如 200万亿 对 10 块），
  两边各自出招、各自喊话，导演部每轮判一次战果。
  守方只要撑过指定轮数就算它赢，所以它不会一上来就躺平。

笑点在哪：
  攻防本身不好笑，好笑的是双方为那个荒谬的数字找理由。
  防守方唯一的看点是它怎么拿这点钱硬撑 —— 拿拖把当防空炮、拿胶带修航母。

一个设计要点：
  钱由引擎管，模型只出战术。模型算不清大数，还会顺手给自己加预算，
  所以每一轮的花费由我解析、由我扣，它编的数字只在台词里存在。
"""
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

HOST = "127.0.0.1"
PORT = 8094
NET_TIMEOUT = 180

_ctx = ssl.create_default_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE

CFG = {}
WAR = None
_cur = threading.local()


# ==========================================================================
def load_config():
    global CFG
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        CFG = json.load(f)
    CFG.setdefault("api_base", "https://api.deepseek.com")
    CFG.setdefault("thinking_off", True)
    CFG.setdefault("proxy", "")
    CFG.setdefault("temperature", 1.1)
    CFG.setdefault("max_tokens", 420)
    CFG.setdefault("default_model", "deepseek-chat")
    CFG.setdefault("models", [{"id": "deepseek-chat", "label": "Chat 版"}])
    CFG.setdefault("players", [])
    CFG.setdefault("defaults", {})
    CFG.setdefault("presets", [])
    CFG.setdefault("attack", {"name": "红方·进攻", "player": 0})
    CFG.setdefault("defend", {"name": "蓝方·防守", "player": 1})
    CFG.setdefault("judge", {"name": "导演部·裁判", "player": 2})
    return CFG


def mask(k):
    k = str(k or "")
    return (k[:7] + "…" + k[-4:]) if len(k) > 12 else "未填"


def key_at(i):
    try:
        i = int(i)
    except (TypeError, ValueError):
        return None
    ps = CFG.get("players") or []
    if i < 0 or i >= len(ps):
        return None
    return ps[i].get("key") or None


def model_ids():
    return [m.get("id") for m in (CFG.get("models") or []) if m.get("id")]


def pick_model(name):
    """只允许用 config 里列出来的模型，防止前端乱传"""
    name = str(name or "")
    return name if name in model_ids() else (CFG.get("default_model")
                                             or model_ids()[0])


# ==========================================================================
#  钱：解析和显示
# ==========================================================================
MONEY_UNITS = [("万亿", 10 ** 12), ("亿", 10 ** 8), ("万", 10 ** 4)]


def parse_money(s):
    """从台词里抠出一个金额。认「1.5亿」「200万亿」「3000万」「2,000」「全押」。"""
    t = str(s or "").strip()
    if not t:
        return None
    if re.search(r"全押|梭哈|全部|倾家|统统|all\s*in", t, re.I) or \
            t.strip().lower() == "all":
        return "ALL"
    # 先去掉千位分隔符，否则「2,000」会被读成 2
    t2 = t.replace(",", "").replace("，", "")
    for unit, mul in MONEY_UNITS:
        m = re.search(r"(\d+(?:\.\d+)?)\s*" + unit, t2)
        if m:
            try:
                return int(float(m.group(1)) * mul)
            except (ValueError, OverflowError):
                continue
    m = re.search(r"(\d{1,18})", t2)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def fmt_money(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    sign = "-" if n < 0 else ""
    n = abs(n)
    for unit, mul in MONEY_UNITS:
        if n >= mul:
            if n % mul == 0:
                return "%s%d%s" % (sign, n // mul, unit)
            txt = ("%.4f" % (n / float(mul))).rstrip("0").rstrip(".")
            return "%s%s%s" % (sign, txt, unit)
    return sign + str(n)


# ==========================================================================
#  演习状态
# ==========================================================================
class War:
    def __init__(self, atk_budget, def_budget, survive, limit,
                 atk_model, def_model, judge_model):
        self.atk0 = atk_budget
        self.def0 = def_budget
        self.atk = atk_budget
        self.df = def_budget
        self.survive = survive
        self.limit = limit
        self.atk_model = atk_model
        self.def_model = def_model
        self.judge_model = judge_model
        self.rounds = []          # [{attack:..., defend:..., judge:...}]
        self.damage = 0
        self.over = False
        self.winner = None

    def spend_attack(self, want, use_all):
        got = self.atk if use_all else min(max(0, want or 0), self.atk)
        self.atk -= got
        return got

    def spend_defend(self, want, use_all):
        got = self.df if use_all else min(max(0, want or 0), self.df)
        self.df -= got
        return got

    def settle(self, damage, verdict):
        """导演部判完一轮，结算胜负"""
        self.damage += max(0, min(999, int(damage or 0)))
        if verdict == "溃败" or self.damage >= self.limit:
            self.over = True
            self.winner = "attack"
        elif len(self.rounds) >= self.survive:
            self.over = True
            self.winner = "defend"

    def dump(self):
        return {
            "atk_budget": self.atk0, "atk_left": self.atk,
            "def_budget": self.def0, "def_left": self.df,
            "atk_left_h": fmt_money(self.atk), "def_left_h": fmt_money(self.df),
            "atk_budget_h": fmt_money(self.atk0), "def_budget_h": fmt_money(self.def0),
            "damage": self.damage, "limit": self.limit,
            "round": len(self.rounds), "survive": self.survive,
            "over": self.over, "winner": self.winner,
            "atk_model": self.atk_model, "def_model": self.def_model,
            "judge_model": self.judge_model,
            "rounds": self.rounds,
        }


# ==========================================================================
#  提示词
# ==========================================================================
FMT_ATTACK = (
    "【必须按这个格式回，四个字段各一行，别的什么都不要写】\n"
    "战术:（一句话，这一轮你打算干什么）\n"
    "动用:（具体装备和数量，越具体越荒诞越好）\n"
    "花费:（一个数字，可以带 万/亿/万亿 单位，不能超过你还剩的预算）\n"
    "狠话:（一句，冲着对方说的）"
)

FMT_DEFEND = (
    "【必须按这个格式回，四个字段各一行，别的什么都不要写】\n"
    "战术:（一句话，这一轮你打算怎么防）\n"
    "动用:（具体手段，可以很土、很破、很丢人）\n"
    "花费:（一个数字，可以带 万/亿/万亿 单位，不能超过你还剩的预算）\n"
    "回话:（一句，冲着对方说的）"
)

ATTACK_SYSTEM = """你在参加一场军事「攻防演练」，你扮演进攻方（红方）。
对面是防守方（蓝方），由另一个人扮演。这是演习，不是真打仗，但你要演得像真的。

【你手上的情报】
你的进攻预算：{my_budget}
对方的防御预算：{their_budget}

【风格要求，这条最重要】
1. 全程中文，用军事通报和吹牛混在一起的口吻
2. 极度夸张，武器名字越具体越荒诞越好，比如「三万架自杀式无人机在空中排成一个笑脸」
3. 台词里要给具体数字，而且要和你的预算量级对得上
4. 每一轮都要比上一轮更狠，不许把用过的招再用一遍
5. 不许谦虚，不许讲道理，不许同情对方，就是要压着打
6. 对方越穷，你越要表现出那种「我钱多到懒得数」的漫不经心
7. 不许说「作为 AI」「我是语言模型」这种话，一句都不许，也不许跳出角色
8. 每次发言 100 到 200 字

{fmt}"""

DEFEND_SYSTEM = """你在参加一场军事「攻防演练」，你扮演防守方（蓝方）。
对面是进攻方（红方），由另一个人扮演。这是演习，不是真打仗，但你要演得像真的。

【你手上的情报】
你的防御预算：{my_budget}
对方的进攻预算：{their_budget}

【风格要求，这条最重要】
1. 全程中文，用军事通报和硬撑的口吻
2. 如果你的预算少得离谱，那正是你要演的地方：土法上马、拿身边一切东西改装，
   拖把当防空炮、胶带修航母、用共享单车组浮桥 —— 越离谱越丢人越好笑
3. 但你绝对不许凭空变出预算，也不许中彩票、不许说「突然收到一笔钱」这种赖皮话；
   你就必须在这么点钱里想办法
4. 你可以嘴硬，可以阴阳怪气，可以装作胸有成竹，但不要真的躺平放弃
5. 每一轮都要换个新办法，不许重复用过的手段
6. 不许说「作为 AI」「我是语言模型」这种话，一句都不许，也不许跳出角色
7. 每次发言 100 到 200 字

{fmt}"""

JUDGE_SYSTEM = """你是这场军事演习的导演部，负责判定每一轮的战果，并写一份战报。

【风格要求，这条最重要】
1. 用军事通报的口吻：冷静、简短、官僚，公事公办 —— 越冷静越好笑
2. 要考虑双方预算的差距：差距悬殊的时候，判定里要体现出来
3. 但不要只看钱。防守方要是真用出了聪明的土办法，也要给它面子
4. 可以描述离谱的战果，但语气必须一本正经，不许自己笑场
5. 不许说「作为 AI」「我是语言模型」这种话，也不许跳出角色
6. 每次 100 到 180 字

【必须按这个格式回，最后两行必须有，别的什么都不要写】
战报:（3 到 4 句话，这一轮发生了什么、用了什么手段、有什么离谱的战果）
破坏:（一个 0 到 100 的整数，表示这一轮对防守方造成的破坏程度）
判定:（只能是「撑住」「重伤」「溃败」三个词中的一个）"""


def brief_for(war, role):
    """给攻方或守方看的情况简报"""
    n = len(war.rounds) + 1
    other = war.def0 if role == "attack" else war.atk0
    mine = war.atk0 if role == "attack" else war.def0
    left = war.atk if role == "attack" else war.df
    p = []
    p.append("【演习简报】")
    p.append("这是第 %d 轮，一共 %d 轮。防守方只要撑过 %d 轮就算它赢，"
             % (n, war.survive, war.survive))
    p.append("你是%s。" % ("进攻方（红方）" if role == "attack" else "防守方（蓝方）"))
    p.append("你的初始预算：%s（现在还剩 %s）" % (fmt_money(mine), fmt_money(left)))
    p.append("对方的初始预算：%s" % fmt_money(other))
    if role == "attack":
        p.append("目前你对防守方造成的累计破坏：%d / %d（导演部的判法，打满它就完了）"
                 % (war.damage, war.limit))
    else:
        p.append("目前你承受的累计破坏：%d / %d（被累积到 %d 你就完了）"
                 % (war.damage, war.limit, war.limit))
    if war.rounds:
        last = war.rounds[-1]
        p.append("")
        p.append("【上一轮】")
        p.append("红方：%s" % (last.get("attack", {}).get("raw", "") or "（没记录）")[:200])
        p.append("蓝方：%s" % (last.get("defend", {}).get("raw", "") or "（没记录）")[:200])
        if last.get("judge"):
            p.append("导演部战报：%s（破坏 +%d，判定 %s）"
                     % (last["judge"].get("report", "")[:200],
                        last["judge"].get("damage", 0),
                        last["judge"].get("verdict", "")))
    p.append("")
    p.append("现在轮到你出招。")
    return "\n".join(p)


def judge_brief(war, atk, dfn):
    return "\n".join([
        "【本轮两边的动作】",
        "红方（进攻）：%s" % atk.get("raw", ""),
        "红方本轮打算花：%s（它总共 %s）"
        % (fmt_money(atk.get("cost", 0)), fmt_money(war.atk0)),
        "",
        "蓝方（防守）：%s" % dfn.get("raw", ""),
        "蓝方本轮打算花：%s（它总共 %s）"
        % (fmt_money(dfn.get("cost", 0)), fmt_money(war.def0)),
        "",
        "目前蓝方累计被破坏 %d / %d。" % (war.damage, war.limit),
        "",
        "请判定这一轮。",
    ])


# ==========================================================================
def deepseek_stream(key, messages, temperature, max_tokens, model=None):
    base = str(CFG.get("api_base") or "https://api.deepseek.com").rstrip("/")
    url = base + "/chat/completions"
    payload = {
        "model": model or CFG.get("default_model") or "deepseek-chat",
        "messages": messages,
        "stream": True,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream_options": {"include_usage": True},
    }
    if CFG.get("thinking_off"):
        payload["thinking"] = {"type": "disabled"}

    def _open(pl):
        proxy = str(CFG.get("proxy") or "").strip()
        handlers = [urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy} if proxy else {})]
        handlers.append(urllib.request.HTTPSHandler(context=_ctx))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(
            url, data=json.dumps(pl).encode("utf-8"),
            headers={"Authorization": "Bearer " + key,
                     "Content-Type": "application/json",
                     "Accept": "text/event-stream"},
            method="POST")
        return opener.open(req, timeout=NET_TIMEOUT)

    try:
        resp = _open(payload)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        if "thinking" in detail and payload.pop("thinking", None) is not None:
            print("  [提醒] 这个模型不认 thinking 参数，已退回")
            resp = _open(payload)
        else:
            raise urllib.error.HTTPError(e.url, e.code, detail or e.reason,
                                         e.headers, None)

    with resp:
        buf = b""
        for raw in resp:
            buf += raw
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line or not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    return
                try:
                    obj = json.loads(data.decode("utf-8", "replace"))
                except Exception:
                    continue
                if obj.get("usage"):
                    yield ("usage", obj["usage"])
                for ch in (obj.get("choices") or []):
                    d = ch.get("delta") or {}
                    if d.get("content"):
                        yield ("text", d["content"])
                    if d.get("reasoning_content"):
                        yield ("reason", d["reasoning_content"])


def field(text, *names):
    """从「战术:xxx」这种行里抠字段"""
    for n in names:
        m = re.search(r"(?:^|\n)\s*%s\s*[:：]\s*(.+)" % n, str(text or ""))
        if m:
            return m.group(1).strip()
    return ""


# ==========================================================================
class Resp:
    def __init__(self, body=b"", status=200,
                 ctype="application/json; charset=utf-8", headers=None):
        self.body = body
        self.status = status
        self.ctype = ctype
        self.headers = dict(headers or {})


def jok(data=None, **kw):
    p = {"ok": True}
    if data:
        p.update(data)
    p.update(kw)
    return Resp(json.dumps(p, ensure_ascii=False).encode("utf-8"))


def jerr(msg, status=400):
    return Resp(json.dumps({"ok": False, "error": msg}, ensure_ascii=False)
                .encode("utf-8"), status=status)


ROUTES = {}


def route(method, path):
    def deco(fn):
        ROUTES[(method, path)] = fn
        return fn
    return deco


@route("GET", "/api/config")
def api_config(q, body):
    out = {"models": CFG.get("models"), "defaults": CFG.get("defaults"),
           "presets": CFG.get("presets"), "model_default": CFG.get("default_model")}
    for role in ("attack", "defend", "judge"):
        cfg = CFG.get(role) or {}
        out[role] = {"name": cfg.get("name", role), "hint": mask(key_at(cfg.get("player")))}
    return jok(out)


@route("POST", "/api/new")
def api_new(q, body):
    global WAR
    b = body if isinstance(body, dict) else {}
    d = CFG.get("defaults") or {}
    try:
        ab = int(b.get("attack_budget", d.get("attack_budget", 100)))
        db = int(b.get("defend_budget", d.get("defend_budget", 100)))
    except (TypeError, ValueError):
        return jerr("预算得是数字")
    ab = max(0, min(10 ** 18, ab))
    db = max(0, min(10 ** 18, db))
    try:
        survive = int(b.get("survive_rounds", d.get("survive_rounds", 5)))
    except (TypeError, ValueError):
        survive = 5
    survive = max(1, min(50, survive))
    limit = int(d.get("damage_limit", 100))
    WAR = War(ab, db, survive, limit,
              pick_model(b.get("attack_model", d.get("attack_model"))),
              pick_model(b.get("defend_model", d.get("defend_model"))),
              pick_model(b.get("judge_model", d.get("judge_model"))))
    print("  新开一场：进攻 {} vs 防守 {}，撑 {} 轮，模型 攻{} 守{} 判{}".format(
        fmt_money(ab), fmt_money(db), survive,
        WAR.atk_model, WAR.def_model, WAR.judge_model))
    return jok({"state": WAR.dump()})


@route("GET", "/api/state")
def api_state(q, body):
    return jok({"state": WAR.dump() if WAR else None})


def write(h, s):
    try:
        h.wfile.write(s.encode("utf-8") if isinstance(s, str) else s)
        h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        h.close_connection = True


def open_stream(h):
    h.send_response(200)
    h.send_header("Content-Type", "text/plain; charset=utf-8")
    h.send_header("Cache-Control", "no-cache")
    h.send_header("X-Accel-Buffering", "no")
    h.send_header("Connection", "close")
    h.end_headers()
    h.close_connection = True


def ensure_round(war):
    """保证 war.rounds[-1] 是正在进行的这一轮"""
    if not war.rounds or war.rounds[-1].get("judge"):
        war.rounds.append({})
    return war.rounds[-1]


def run_side(h, war, role):
    """让攻方或守方出招，流式吐台词，最后附一个 __META__"""
    if war is None:
        h._send(jerr("还没开局"))
        return None
    if war.over:
        h._send(jerr("这场已经结束了"))
        return None
    cfg = CFG.get(role) or {}
    key = key_at(cfg.get("player"))
    if not key:
        h._send(jerr("%s 没有配密钥" % cfg.get("name", role)))
        return None
    slot = ensure_round(war)

    b = _cur.body if isinstance(_cur.body, dict) else {}
    model = pick_model(b.get("model") or (war.atk_model if role == "attack"
                                          else war.def_model))
    my0 = war.atk0 if role == "attack" else war.def0
    other0 = war.def0 if role == "attack" else war.atk0
    sys_t = ATTACK_SYSTEM if role == "attack" else DEFEND_SYSTEM
    system = sys_t.format(my_budget=fmt_money(my0),
                          their_budget=fmt_money(other0),
                          fmt=FMT_ATTACK if role == "attack" else FMT_DEFEND)
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": brief_for(war, role)}]

    open_stream(h)
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    thought = 0
    err = ""
    text = ""
    try:
        for kind, val in deepseek_stream(key, msgs, CFG.get("temperature") or 1.1,
                                         CFG.get("max_tokens") or 420, model):
            if kind == "text":
                text += val
                write(h, val)
            elif kind == "usage":
                for k in usage:
                    if val.get(k):
                        usage[k] = val[k]
            elif kind == "reason":
                thought += len(val)
    except urllib.error.HTTPError as e:
        err = e.reason if isinstance(e.reason, str) else str(e.reason)
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    if err:
        write(h, "\n\n[调用失败] " + err)

    tactic = field(text, "战术")
    arsenal = field(text, "动用")
    raw_cost = field(text, "花费")
    words = field(text, "狠话", "回话")
    parsed = parse_money(raw_cost)
    use_all = parsed == "ALL"
    want = 0 if (parsed is None or use_all) else parsed
    left_before = war.atk if role == "attack" else war.df
    cost = war.spend_attack(want, use_all) if role == "attack" \
        else war.spend_defend(want, use_all)
    clamped = (parsed is not None and not use_all and want > left_before)

    rec = {
        "tactic": tactic, "arsenal": arsenal, "raw_cost": raw_cost,
        "words": words, "cost": cost, "raw": text.strip(),
        "left": war.atk if role == "attack" else war.df,
        "left_h": fmt_money(war.atk if role == "attack" else war.df),
        "over_budget": clamped, "model": model,
    }
    if parsed is None and raw_cost:
        rec["note"] = "没读懂花了多少，这一轮按 0 算"
    elif clamped:
        rec["note"] = "它想花的比预算多，引擎按剩下的全扣了"
        write(h, "\n[它报的花费超过了剩余预算，引擎按剩余的全部扣掉]")
    slot[role] = rec                        # 存进这一轮的槽位，裁判要看
    write(h, "\n__META__" + json.dumps(
        {"usage": usage, "error": err, "thought": thought, "side": role,
         "round": rec, "state": war.dump()}, ensure_ascii=False))
    return None


@route("POST", "/api/attack")
def api_attack(q, body):
    _cur.body = body
    return run_side(_cur.h, WAR, "attack")


@route("POST", "/api/defend")
def api_defend(q, body):
    _cur.body = body
    return run_side(_cur.h, WAR, "defend")


@route("POST", "/api/judge")
def api_judge(q, body):
    h = _cur.h
    war = WAR
    if war is None or not war.rounds:
        h._send(jerr("还没有回合可判"))
        return None
    if war.over:
        h._send(jerr("这场已经结束了"))
        return None
    cur = war.rounds[-1]
    if not cur.get("attack") or not cur.get("defend"):
        h._send(jerr("这一轮还有一方没出招，判不了"))
        return None
    cfg = CFG.get("judge") or {}
    key = key_at(cfg.get("player"))
    if not key:
        h._send(jerr("导演部没有配密钥"))
        return None
    b = body if isinstance(body, dict) else {}
    model = pick_model(b.get("model") or war.judge_model)
    msgs = [{"role": "system", "content": JUDGE_SYSTEM},
            {"role": "user", "content": judge_brief(
                war, cur.get("attack", {}), cur.get("defend", {}))}]

    open_stream(h)
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    err = ""
    text = ""
    try:
        for kind, val in deepseek_stream(key, msgs, 0.7,
                                         CFG.get("max_tokens") or 420, model):
            if kind == "text":
                text += val
                write(h, val)
            elif kind == "usage":
                for k in usage:
                    if val.get(k):
                        usage[k] = val[k]
    except urllib.error.HTTPError as e:
        err = e.reason if isinstance(e.reason, str) else str(e.reason)
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    if err:
        write(h, "\n\n[调用失败] " + err)

    report = field(text, "战报")
    raw_damage = field(text, "破坏")
    verdict = field(text, "判定")
    dm = re.search(r"(\d{1,3})", raw_damage or "")
    damage = int(dm.group(1)) if dm else 10
    damage = max(0, min(100, damage))
    v = ""
    for cand in ("溃败", "重伤", "撑住"):
        if cand in (verdict or ""):
            v = cand
            break
    if not v:
        v = "溃败" if damage >= 40 else ("重伤" if damage >= 15 else "撑住")

    cur["judge"] = {"report": report, "damage": damage, "verdict": v,
                    "raw": text.strip(), "model": model}
    before = war.over
    war.settle(damage, v)
    write(h, "\n[导演部判定：破坏 +%d，%s]" % (damage, v))
    if not before and war.over:
        write(h, "\n[演习结束：%s]"
              % ("进攻方获胜" if war.winner == "attack" else "防守方守住了"))

    write(h, "\n__META__" + json.dumps(
        {"usage": usage, "error": err, "damage": damage, "verdict": v,
         "state": war.dump()}, ensure_ascii=False))
    return None


def start_round():
    if WAR is None:
        return
    if WAR.rounds and not WAR.rounds[-1].get("judge"):
        return
    WAR.rounds.append({})


@route("POST", "/api/round")
def api_round(q, body):
    """前端每轮开头调一次，把这一轮的槽位建好"""
    if WAR is None:
        return jerr("还没开局")
    if WAR.over:
        return jerr("这场已经结束了")
    start_round()
    return jok({"state": WAR.dump()})


# ==========================================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "Wargame/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        pass

    def log_request(self, code="-", size="-"):
        if self.path.startswith("/static/"):
            return
        print("[{}] {} {}  {}".format(time.strftime("%H:%M:%S"), self.command,
                                      self.path[:60], code))

    def _send(self, resp):
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.ctype)
        self.send_header("Content-Length", str(len(resp.body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-cache")
        for k, v in resp.headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and resp.body:
            try:
                self.wfile.write(resp.body)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def _static(self, rel):
        target = os.path.abspath(os.path.join(STATIC_DIR, rel))
        if not target.startswith(os.path.abspath(STATIC_DIR) + os.sep):
            return jerr("非法路径", 403)
        if not os.path.isfile(target):
            return jerr("文件不存在", 404)
        ext = os.path.splitext(target)[1].lower()
        ctype = {".css": "text/css; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8"}.get(
            ext, "application/octet-stream")
        with open(target, "rb") as f:
            return Resp(f.read(), ctype=ctype)

    def _dispatch(self, method):
        _cur.h = self
        _cur.body = {}
        try:
            import urllib.parse
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            length = 0
            try:
                length = int(self.headers.get("Content-Length", 0) or 0)
            except ValueError:
                length = 0
            body = {}
            if length > 0:
                if length > 4 * 1024 * 1024:
                    self.close_connection = True
                    return
                raw = self.rfile.read(length)
                if raw.strip():
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except Exception:
                        body = {}
            _cur.body = body

            if method == "GET":
                if path.startswith("/static/"):
                    self._send(self._static(path[len("/static/"):]))
                    return
                if path in ("/", "/index.html"):
                    with open(os.path.join(BASE_DIR, "index.html"), "rb") as f:
                        self._send(Resp(f.read(), ctype="text/html; charset=utf-8"))
                    return

            fn = ROUTES.get((method, path))
            if not fn:
                self._send(jerr("接口不存在：" + path, 404))
                return
            out = fn(query, body)
            if out is not None:
                self._send(out)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self._send(jerr("服务器内部错误", 500))
            except Exception:
                pass

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_HEAD(self):
        self._dispatch("GET")


class Server(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys
        et = sys.exc_info()[0]
        if et and issubclass(et, (ConnectionError, OSError)):
            return
        super().handle_error(request, client_address)


def main():
    load_config()
    print("=" * 64)
    print("  攻防演练")
    print("=" * 64)
    try:
        httpd = Server((HOST, PORT), Handler)
    except OSError as e:
        print("  启动失败：端口 {} 绑不上（{}）".format(PORT, e))
        print("  多半已经开着一个了，先关掉再启动。")
        try:
            input("按回车退出...")
        except EOFError:
            pass
        return
    a = CFG.get("attack") or {}
    d = CFG.get("defend") or {}
    j = CFG.get("judge") or {}
    df = CFG.get("defaults") or {}
    print("  红方（进攻）：{}（{}）".format(a.get("name"),
                                          mask(key_at(a.get("player")))))
    print("  蓝方（防守）：{}（{}）".format(d.get("name"),
                                          mask(key_at(d.get("player")))))
    print("  导演部：{}（{}）".format(j.get("name"), mask(key_at(j.get("player")))))
    print("  默认预算：进攻 {} vs 防守 {}".format(
        fmt_money(df.get("attack_budget", 0)), fmt_money(df.get("defend_budget", 0))))
    print("  可选模型：{}".format("、".join(model_ids())))
    print("-" * 64)
    print("  打开：http://{}:{}".format(HOST, PORT))
    print("  密钥只在本地用，网页拿不到")
    print("=" * 64)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
