/* 攻防演练 —— 前端 */
(function () {
  "use strict";

  const $ = function (id) { return document.getElementById(id); };
  const MARK = "__META__";

  let CFG = null;
  let ST = null;
  let BUSY = false;
  let ABORTS = [];
  let SAID_OVER = false;
  let USAGE = { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 };

  /* ================= 小工具 ================= */
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function toast(msg, type) {
    const el = document.createElement("div");
    el.className = "toast" + (type ? " " + type : "");
    el.textContent = msg;
    $("toastBox").appendChild(el);
    setTimeout(function () {
      el.style.transition = "opacity .25s";
      el.style.opacity = "0";
      setTimeout(function () { el.remove(); }, 260);
    }, type === "err" ? 4200 : 2000);
  }

  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  function visible(full) {
    const i = full.indexOf(MARK);
    if (i >= 0) return full.slice(0, i);
    for (let k = Math.min(MARK.length - 1, full.length); k > 1; k--) {
      if (full.slice(-k) === MARK.slice(0, k)) return full.slice(0, full.length - k);
    }
    return full;
  }

  /* 金额：前端也要能认「200万亿」这种输入 */
  const UNITS = [["万亿", 1e12], ["亿", 1e8], ["万", 1e4]];

  function parseMoney(s) {
    s = String(s == null ? "" : s).trim();
    if (!s) return null;
    for (let i = 0; i < UNITS.length; i++) {
      const u = UNITS[i][0];
      const m = new RegExp("(\\d+(?:\\.\\d+)?)\\s*" + u).exec(s);
      if (m) return Math.round(parseFloat(m[1]) * UNITS[i][1]);
    }
    const clean = s.replace(/[,\s，]/g, "");
    if (/^\d+$/.test(clean)) return parseInt(clean, 10);
    const m2 = /(\d+)/.exec(s);
    return m2 ? parseInt(m2[1], 10) : null;
  }

  function fmtMoney(n) {
    n = Number(n) || 0;
    for (let i = 0; i < UNITS.length; i++) {
      const u = UNITS[i][0], mul = UNITS[i][1];
      if (n >= mul) {
        const v = n / mul;
        const txt = Number.isInteger(v) ? String(v)
          : v.toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
        return txt + u;
      }
    }
    return String(n);
  }

  function addUsage(u) {
    if (!u) return;
    USAGE.prompt_tokens += u.prompt_tokens || 0;
    USAGE.completion_tokens += u.completion_tokens || 0;
    USAGE.total_tokens += u.total_tokens ||
      ((u.prompt_tokens || 0) + (u.completion_tokens || 0));
    $("pTokens").textContent = USAGE.total_tokens + " tokens";
  }

  /* ================= 流式请求 ================= */
  async function streamPost(url, payload, onText) {
    const ctl = new AbortController();
    ABORTS.push(ctl);
    let res;
    try {
      res = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {}), signal: ctl.signal
      });
    } catch (e) {
      ABORTS = ABORTS.filter(function (x) { return x !== ctl; });
      if (e && e.name === "AbortError") return { text: "", meta: null, error: "已停止" };
      return { text: "", meta: null, error: "请求发不出去：" + (e && e.message) };
    }
    if (!res.ok) {
      ABORTS = ABORTS.filter(function (x) { return x !== ctl; });
      let msg = "HTTP " + res.status;
      try { const j = await res.json(); msg = j.error || msg; } catch (e) { }
      return { text: "", meta: null, error: msg };
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let full = "";
    try {
      while (true) {
        const r = await reader.read();
        if (r.done) break;
        full += dec.decode(r.value, { stream: true });
        onText(visible(full));
      }
    } catch (e) {
      if (!(e && e.name === "AbortError")) {
        ABORTS = ABORTS.filter(function (x) { return x !== ctl; });
        return { text: visible(full), meta: null, error: String(e && e.message || e) };
      }
    }
    ABORTS = ABORTS.filter(function (x) { return x !== ctl; });
    const idx = full.indexOf(MARK);
    const text = (idx >= 0 ? full.slice(0, idx) : full).replace(/\s+$/, "");
    let meta = null;
    if (idx >= 0) {
      try { meta = JSON.parse(full.slice(idx + MARK.length)); } catch (e) { }
    }
    onText(text);
    return { text: text, meta: meta, error: meta && meta.error };
  }

  async function plainPost(url, payload) {
    try {
      const r = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {})
      });
      return await r.json();
    } catch (e) {
      return { ok: false, error: e.message };
    }
  }

  /** 流式输出时直接往面板里写字（不用 innerHTML，免得嵌套 .say） */
  function liveSay(id, text) {
    const box = $(id);
    box.className = "say live";
    box.textContent = text;
  }

  /* ================= 渲染 ================= */
  function render() {
    if (!ST) {
      $("pRound").textContent = "第 0 轮";
      $("barAtk").style.width = "0%";
      $("barDef").style.width = "0%";
      $("barDmg").style.width = "0%";
      $("numAtk").textContent = "-";
      $("numDef").textContent = "-";
      $("numDmg").textContent = "0 / 100";
      $("ratioNote").textContent = "";
      return;
    }
    const done = ST.rounds.filter(function (r) { return r.judge; }).length;
    $("pRound").textContent = ST.over
      ? "演习结束" : ("第 " + (countStarted()) + " / " + ST.survive + " 轮");
    $("atkModel").textContent = " · " + (ST.atk_model || "");
    $("defModel").textContent = " · " + (ST.def_model || "");
    $("judgeModel").textContent = " · " + (ST.judge_model || "");

    // 兵力对比条：按两边初始预算的最大值缩放。这就是笑点所在 ——
    // 10 对 200万亿 的时候，防守方的条会细成一根头发丝。
    const mx = Math.max(ST.atk_budget, ST.def_budget, 1);
    const aw = Math.round(ST.atk_left / mx * 1000) / 10;
    const dw = Math.round(ST.def_left / mx * 1000) / 10;
    $("barAtk").style.width = aw + "%";
    $("barDef").style.width = (ST.def_left > 0 ? Math.max(0.6, dw) : 0) + "%";
    $("numAtk").textContent = ST.atk_left_h;
    $("numDef").textContent = ST.def_left_h;

    const dm = Math.min(100, ST.damage / Math.max(1, ST.limit) * 100);
    $("barDmg").style.width = dm + "%";
    $("numDmg").textContent = ST.damage + " / " + ST.limit;

    if (ST.atk_budget > 0 && ST.def_budget > 0) {
      const hi = Math.max(ST.atk_budget, ST.def_budget);
      const lo = Math.min(ST.atk_budget, ST.def_budget);
      if (lo > 0 && hi / lo >= 100) {
        $("ratioNote").textContent = " · 兵力对比 " + Math.round(hi / lo) + " 倍";
      } else {
        $("ratioNote").textContent = " · 势均力敌";
      }
    }

    const last = ST.rounds.length ? ST.rounds[ST.rounds.length - 1] : null;
    paintSide("atkSay", last && last.attack, "红方");
    paintSide("defSay", last && last.defend, "蓝方");
    paintJudge("judgeSay", last && last.judge, last);

    const hist = ST.rounds.filter(function (r) { return r.attack || r.defend; });
    $("histSub").textContent = hist.length ? "共 " + hist.length + " 轮" : "";
    $("hist").innerHTML = hist.length
      ? hist.map(function (r, i) {
        const hh = '<div class="hh"><b>第 ' + (i + 1) + " 轮</b>" +
          (r.attack ? '<span class="tagx">红方 ' + esc(fmtMoney(r.attack.cost)) + "</span>" : "") +
          (r.defend ? '<span class="tagx">蓝方 ' + esc(fmtMoney(r.defend.cost)) + "</span>" : "") +
          (r.judge ? '<span class="tagx">破坏 +' + r.judge.damage + " · " +
            esc(r.judge.verdict) + "</span>" : "") + "</div>";
        const ln = function (cls, who, txt) {
          return txt ? '<div class="ln ' + cls + '"><em>' + who + "</em>" +
            esc(txt) + "</div>" : "";
        };
        return '<div class="hr">' + hh +
          ln("atk", "红方", r.attack && r.attack.raw) +
          ln("def", "蓝方", r.defend && r.defend.raw) +
          ln("jud", "导演部", r.judge && r.judge.raw) +
          "</div>";
      }).join("")
      : '<div class="empty">还没开始</div>';

    if (ST.over && !SAID_OVER) {
      SAID_OVER = true;
      toast(ST.winner === "attack"
        ? "演习结束：进攻方获胜" : "演习结束：防守方守住了！", "ok");
    }
  }

  function countStarted() {
    if (!ST) return 0;
    let n = 0;
    for (let i = 0; i < ST.rounds.length; i++) {
      const r = ST.rounds[i];
      if (r.attack || r.defend || r.judge) n++;
    }
    return Math.max(1, n);
  }

  function paintSide(id, rec, who) {
    const box = $(id);
    box.className = "say";
    if (!rec) {
      box.innerHTML = '<div class="empty">还没出招</div>';
      return;
    }
    const note = rec.note ? '<div class="kv"><span class="k">注意</span><span class="v hot">' +
      esc(rec.note) + "</span></div>" : "";
    box.innerHTML =
      (rec.tactic ? '<div class="kv"><span class="k">战术</span><span class="v">' +
        esc(rec.tactic) + "</span></div>" : "") +
      (rec.arsenal ? '<div class="kv"><span class="k">动用</span><span class="v">' +
        esc(rec.arsenal) + "</span></div>" : "") +
      '<div class="kv"><span class="k">花费</span><span class="v">' +
      esc(fmtMoney(rec.cost)) + "（它自己说 " + esc(rec.raw_cost || "没说") +
      "，剩 " + esc(rec.left_h || "-") + "）</span></div>" + note +
      (rec.words ? '<div class="talk">' + esc(rec.words) + "</div>" : "");
  }

  function paintJudge(id, rec, round) {
    const box = $(id);
    box.className = "say";
    if (!rec) {
      box.innerHTML = '<div class="empty">等双方出完招再判</div>';
      return;
    }
    let cls = "c";
    if (rec.verdict === "溃败") cls = "a";
    else if (rec.verdict === "重伤") cls = "b";
    box.innerHTML = '<div class="rep">' + esc(rec.report || "") + "</div>" +
      '<div><span class="verdict ' + cls + '">破坏 +' + rec.damage +
      " · " + esc(rec.verdict) + "</span></div>";
  }

  function setBusy(on) {
    BUSY = on;
    $("btnNew").disabled = on;
    $("btnTurn").disabled = on;
    $("btnAuto").disabled = on;
    $("btnStop").style.display = on ? "" : "none";
    $("btnAuto").textContent = on ? "进行中…" : "自动开打";
  }

  /* ================= 开局 ================= */
  async function newGame() {
    const ab = parseMoney($("bAtk").value);
    const db = parseMoney($("bDef").value);
    if (ab === null || db === null) { toast("预算填得不对", "err"); return false; }
    const j = await plainPost("/api/new", {
      attack_budget: ab, defend_budget: db,
      survive_rounds: parseInt($("rounds").value, 10) || 5,
      attack_model: $("mAtk").value,
      defend_model: $("mDef").value,
      judge_model: $("mJudge").value
    });
    if (!j.ok) { toast(j.error || "开不了局", "err"); return false; }
    ST = j.state;
    USAGE = { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 };
    SAID_OVER = false;
    $("pTokens").textContent = "0 tokens";
    render();
    toast("开打：" + fmtMoney(ab) + " 对 " + fmtMoney(db), "ok");
    return true;
  }

  /* ================= 一轮 ================= */
  async function doRound() {
    if (!ST || ST.over) return false;
    await plainPost("/api/round", {});
    const md = { attack_model: $("mAtk").value, defend_model: $("mDef").value,
                 judge_model: $("mJudge").value };

    // 攻方
    liveSay("atkSay", "（红方正在调兵…）");
    let r = await streamPost("/api/attack", { model: md.attack_model },
      function (t) { liveSay("atkSay", t || "（正在调兵…）"); });
    if (r.meta) addUsage(r.meta.usage);
    if (!r.meta) { toast(r.error || "红方这一步失败了", "err"); return false; }
    if (r.meta.state) ST = r.meta.state;
    render();
    if (!BUSY) return false;

    // 守方
    liveSay("defSay", "（蓝方正在想办法…）");
    r = await streamPost("/api/defend", { model: md.defend_model },
      function (t) { liveSay("defSay", t || "（正在想办法…）"); });
    if (r.meta) addUsage(r.meta.usage);
    if (!r.meta) { toast(r.error || "蓝方这一步失败了", "err"); return false; }
    if (r.meta.state) ST = r.meta.state;
    render();
    if (!BUSY) return false;

    // 导演部
    liveSay("judgeSay", "（导演部正在研判…）");
    r = await streamPost("/api/judge", { model: md.judge_model },
      function (t) { liveSay("judgeSay", t || "（正在研判…）"); });
    if (r.meta) addUsage(r.meta.usage);
    if (!r.meta) { toast(r.error || "导演部判不了", "err"); return false; }
    if (r.meta.state) ST = r.meta.state;
    render();
    return true;
  }

  async function autoPlay() {
    if (BUSY) return;
    if (!ST || ST.over) {
      const ok = await newGame();
      if (!ok) return;
    }
    setBusy(true);
    let guard = 0;
    while (BUSY && ST && !ST.over && guard < 80) {
      guard += 1;
      const done = await doRound();
      if (!done) break;
      if (!BUSY) break;
      await sleep(500);
    }
    setBusy(false);
  }

  /* ================= 启动 ================= */
  async function boot() {
    try {
      const r = await fetch("/api/config");
      CFG = await r.json();
    } catch (e) {
      toast("连不上本地服务，确认 wargame.py 还在跑", "err");
      return;
    }
    if (!CFG || !CFG.ok) { toast("读配置失败", "err"); return; }

    const opts = (CFG.models || []).map(function (m) {
      return '<option value="' + esc(m.id) + '">' + esc(m.label) + "</option>";
    }).join("");
    $("mAtk").innerHTML = opts;
    $("mDef").innerHTML = opts;
    $("mJudge").innerHTML = opts;
    const d = CFG.defaults || {};
    $("mAtk").value = d.attack_model || CFG.model_default;
    $("mDef").value = d.defend_model || CFG.model_default;
    $("mJudge").value = d.judge_model || CFG.model_default;
    $("bAtk").value = String(d.attack_budget || 100);
    $("bDef").value = String(d.defend_budget || 100);
    $("rounds").value = String(d.survive_rounds || 5);

    const showHints = function () {
      const a = parseMoney($("bAtk").value);
      const b = parseMoney($("bDef").value);
      $("hAtk").textContent = a === null ? "看不懂这个数" : fmtMoney(a);
      $("hDef").textContent = b === null ? "看不懂这个数" : fmtMoney(b);
      $("hAtk").className = "hint" + (a === null ? " big" : "");
      $("hDef").className = "hint" + (b === null ? " big" : "");
    };
    $("bAtk").oninput = showHints;
    $("bDef").oninput = showHints;
    showHints();

    $("presets").innerHTML = (CFG.presets || []).map(function (p, i) {
      return '<button class="pre" data-i="' + i + '"><b>' + esc(p.name) + "</b>　" +
        esc(fmtMoney(p.attack_budget)) + " × " + esc(fmtMoney(p.defend_budget)) +
        "</button>";
    }).join("");
    document.querySelectorAll(".pre").forEach(function (el) {
      el.onclick = function () {
        const p = CFG.presets[parseInt(el.getAttribute("data-i"), 10)];
        $("bAtk").value = String(p.attack_budget);
        $("bDef").value = String(p.defend_budget);
        showHints();
        toast(p.name + "：" + (p.note || ""));
      };
    });

    $("btnNew").onclick = newGame;
    $("btnTurn").onclick = async function () {
      if (BUSY) return;
      if (!ST || ST.over) { if (!await newGame()) return; }
      setBusy(true);
      await doRound();
      setBusy(false);
    };
    $("btnAuto").onclick = autoPlay;
    $("btnStop").onclick = function () {
      BUSY = false;
      ABORTS.forEach(function (c) { try { c.abort(); } catch (e) { } });
      ABORTS = [];
      setBusy(false);
      toast("已停下", "ok");
    };

    const st = await (await fetch("/api/state")).json();
    if (st.state) ST = st.state;
    render();
  }

  boot();
})();
