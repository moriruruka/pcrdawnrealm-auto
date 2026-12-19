(function () {
  "use strict";

  // 1) 常量与 DOM 缓存助手
  const T = new URLSearchParams(location.search).get("t") || "";
  const LOG_MAX = 4000;
  const POLL_VISIBLE_MS = 1000;
  const POLL_HIDDEN_MS = 2500;
  const SCROLL_STICK_PX = 8;

  const _domCache = new Map();
  function $(sel, root) {
    if (!root && sel.startsWith("#") && !/[ .:\[>+~]/.test(sel.slice(1))) {
      if (_domCache.has(sel)) return _domCache.get(sel);
      const el = document.querySelector(sel);
      if (el) _domCache.set(sel, el);
      return el;
    }
    return (root || document).querySelector(sel);
  }

  function $$(sel, root) {
    return Array.from((root || document).querySelectorAll(sel));
  }

  function fmtDuration(sec) {
    const total = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function toast(msg, kind) {
    const box = $("#toast-box");
    if (!box || !msg) return;
    const text = String(msg);
    const long = text.length > 36 || text.includes("\n");
    const item = document.createElement("div");
    item.className = "toast" + (kind ? " is-" + kind : "") + (long ? " is-long" : "");
    item.textContent = text;
    item.title = "点击关闭";
    let gone = false;
    let timer = 0;
    const dismiss = () => {
      if (gone) return;
      gone = true;
      clearTimeout(timer);
      item.classList.add("is-out");
      setTimeout(() => item.remove(), 220);
    };
    item.addEventListener("click", dismiss);
    box.appendChild(item);
    while (box.children.length > 4) box.firstElementChild.remove();
    // 短提示 3.2 秒，长提示（带换行的报错 / 路径说明）停 7 秒，点一下也能立刻关
    timer = setTimeout(dismiss, long ? 7000 : 3200);
  }

  // 2) 请求层
  function withToken(path) {
    if (!T) return path;
    const sep = path.includes("?") ? "&" : "?";
    return path + sep + "t=" + encodeURIComponent(T);
  }

  async function api(path, opts) {
    const cfg = Object.assign({}, opts);
    const headers = Object.assign({}, cfg.headers);
    if (cfg.body !== undefined && typeof cfg.body !== "string") {
      cfg.body = JSON.stringify(cfg.body);
      headers["Content-Type"] = "application/json";
      if (!cfg.method) cfg.method = "POST";
    } else if (cfg.method && cfg.method.toUpperCase() === "POST" && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    cfg.headers = headers;

    const res = await fetch(withToken(path), cfg);
    if (res.status === 403) {
      S.authDead = true;
      stopPoll();
      const banner = $("#auth-banner");
      if (banner) banner.hidden = false;
      throw new Error("令牌失效，请重启应用");
    }

    let data = {};
    try {
      data = await res.json();
    } catch (_) {
      data = {};
    }

    if (!res.ok) {
      throw new Error(data.error || data.msg || `请求失败 (${res.status})`);
    }
    return data;
  }

  // 3) 状态管理
  const S = {
    menu: null,
    state: null,
    logLines: [],
    logNext: 0,
    filter: "",
    follow: true,
    tab: "run",
    pollTimer: null,
    polling: false,
    authDead: false,
    askingShown: false,
    optsDraft: null,
    optsDirty: false,
  };

  // 第二部分占位函数
  function renderOpts(maze) { /* （第二部分） */ }
  function collectMazeOpts() { /* （第二部分） */ return {}; }
  function renderQueueSummary() { /* （第二部分） */ }
  function renderLastResult(last) { /* （第二部分） */ }
  function renderAccounts(accounts) { /* （第二部分） */ }
  function renderScanButtons(scanList) { /* （第二部分） */ }
  function renderOtherActions(otherList) { /* （第二部分） */ }
  function renderSim(sim) { /* （第二部分） */ }
  function loadStats() { /* （第二部分） */ }
  function initPart2() { /* （第二部分） */ }

  // 4) 轮询与状态渲染
  function pollInterval() {
    return document.hidden ? POLL_HIDDEN_MS : POLL_VISIBLE_MS;
  }

  function stopPoll() {
    if (S.pollTimer) {
      clearTimeout(S.pollTimer);
      S.pollTimer = null;
    }
  }

  function schedulePoll(delay) {
    stopPoll();
    if (S.authDead) return;
    S.pollTimer = setTimeout(pollLoop, typeof delay === "number" ? delay : pollInterval());
  }

  async function pollLoop() {
    S.pollTimer = null;
    if (S.authDead) return;
    await poll();
    if (!S.authDead) schedulePoll();
  }

  function updateStatusUI(st) {
    const running = !!st.running;
    const asking = !!st.asking;
    const stopAsked = !!st.stop_asked;
    const dur = fmtDuration(st.seconds || 0);

    const dot = $("#dot");
    const what = $("#what");
    const doing = $("#doing");

    let dotClass = "is-idle";
    let badgeText = "空闲";
    if (asking) {
      dotClass = "is-warn";
      badgeText = "等待确认";
    } else if (running && stopAsked) {
      dotClass = "is-warn";
      badgeText = "正在停止";
    } else if (running) {
      dotClass = "is-running";
      badgeText = "运行中";
    }

    if (dot) dot.className = "status-dot " + dotClass;
    if (what) {
      what.textContent = running
        ? `${st.name || st.key || "运行中"} · ${dur}`
        : "空闲";
    }
    if (doing) {
      doing.textContent = st.doing || (running ? "执行中…" : "等待指令");
    }

    const badge = $("#run-badge");
    if (badge) {
      badge.className = "state-pill " + dotClass;
      badge.textContent = badgeText;
    }
    const taskName = $("#run-task-name");
    if (taskName) {
      taskName.textContent = running ? (st.name || st.key || "运行中") : "等待开始";
    }
    const timerEl = $("#run-timer");
    if (timerEl) timerEl.textContent = dur;

    const runDoing = $("#run-doing");
    if (runDoing) {
      runDoing.textContent = st.doing || (running ? "正在执行任务…" : "当前空闲，确认排队与账号后点击开始");
    }

    const factsEl = $("#run-facts");
    if (factsEl) {
      const facts = st.facts && typeof st.facts === "object" ? Object.entries(st.facts) : [];
      if (facts.length > 0) {
        factsEl.hidden = false;
        factsEl.innerHTML = "";
        for (const [k, v] of facts) {
          if (v === null || v === undefined || v === "") continue;
          const chip = document.createElement("span");
          chip.className = "fact-chip";
          chip.textContent = `${k}: ${v}`;
          factsEl.appendChild(chip);
        }
        if (!factsEl.childNodes.length) factsEl.hidden = true;
      } else {
        factsEl.hidden = true;
        factsEl.innerHTML = "";
      }
    }

    // 按钮可用态
    const btnStart = $("#btn-start");
    const btnStop = $("#btn-stop");
    const btnForce = $("#btn-force");
    const mazeReady = !(S.menu && S.menu.maze && S.menu.maze.ready === false);

    if (btnStart) {
      btnStart.hidden = running;
      btnStart.disabled = running || !mazeReady;
    }
    if (btnStop) {
      btnStop.hidden = !running;
      btnStop.disabled = !running || stopAsked;
    }
    if (btnForce) {
      btnForce.hidden = !running;
      btnForce.disabled = !running;
    }

    // 提问栏 #ask
    const askBar = $("#ask");
    const askWhy = $("#ask-why");
    const askInput = $("#ask-text");
    if (askBar) {
      if (asking) {
        askBar.hidden = false;
        if (askWhy) askWhy.textContent = st.doing || st.why || "请输入指令";
        if (!S.askingShown && askInput) {
          askInput.focus();
        }
        S.askingShown = true;
      } else {
        askBar.hidden = true;
        S.askingShown = false;
      }
    }

    // restart 提示
    const restartBar = $("#restart-bar");
    if (restartBar) {
      restartBar.hidden = !st.restart;
    }

    // 模拟程序状态条同步
    if (st.sim) {
      updateSimPill(st.sim);
      renderSim(st.sim);
    }

    if (st.last) {
      renderLastResult(st.last);
    }
  }

  // 模拟程序状态：后端 sim.state 给的是中文（"在" / "模拟正在准备" / "没接模拟"，见 sim/simulator.py），
  // 英文键只是兜底兼容；两边（底部状态条 + 模拟程序卡片）共用这一张表。
  const SIM_STATE_INFO = {
    "在": { text: "就绪", pill: "模拟程序 就绪", cls: "is-running" },
    "模拟正在准备": { text: "准备中", pill: "模拟程序 准备中", cls: "is-run" },
    "没接模拟": { text: "未连接", pill: "模拟程序 未连接", cls: "is-idle" },
    ready: { text: "就绪", pill: "模拟程序 就绪", cls: "is-running" },
    busy: { text: "忙碌中", pill: "模拟程序 忙碌", cls: "is-warn" },
    missing: { text: "未安装", pill: "模拟程序 未安装", cls: "is-idle" },
    error: { text: "异常", pill: "模拟程序 异常", cls: "is-warn" },
  };

  function simStateInfo(state) {
    return SIM_STATE_INFO[state] || { text: state || "--", pill: `模拟程序 ${state || "--"}`, cls: "is-idle" };
  }

  function updateSimPill(sim) {
    const pill = $("#status-sim");
    if (!pill || !sim) return;
    pill.textContent = simStateInfo(sim.state).pill;
  }

  async function poll() {
    if (S.polling || S.authDead) return;
    S.polling = true;
    try {
      const data = await api(`/api/state?since=${S.logNext}`);
      S.state = data;

      if (typeof data.from === "number" && data.from === 0 && S.logNext > 0) {
        S.logLines = [];
        const logEl = $("#log");
        if (logEl) logEl.textContent = "";
      }

      if (Array.isArray(data.lines) && data.lines.length > 0) {
        appendLogLines(data.lines);
      }

      if (typeof data.next === "number") {
        S.logNext = data.next;
      } else if (Array.isArray(data.lines)) {
        S.logNext += data.lines.length;
      }

      updateStatusUI(data);
    } catch (err) {
      if (!S.authDead) {
        const doing = $("#doing");
        if (doing) doing.textContent = "连接中断，正在重试…";
      }
    } finally {
      S.polling = false;
    }
  }

  // 5) 视图切换
  function switchTab(tab) {
    const panes = $$("#view section[data-pane]");
    const target = panes.some((p) => p.dataset.pane === tab) ? tab : "run";
    S.tab = target;
    if (location.hash.slice(1) !== target) {
      history.replaceState(null, "", "#" + target);
    }

    for (const btn of $$("#nav [data-tab]")) {
      btn.classList.toggle("is-active", btn.dataset.tab === target);
    }
    for (const sec of panes) {
      sec.classList.toggle("is-active", sec.dataset.pane === target);
    }

    if (target === "log" && S.follow) {
      requestAnimationFrame(scrollLogToBottom);
    } else if (target === "stats") {
      loadStats();
    }
  }

  function bindNav() {
    const nav = $("#nav");
    if (nav) {
      nav.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-tab]");
        if (!btn) return;
        switchTab(btn.dataset.tab);
      });
    }
    const gotoOpts = $("#btn-goto-opts");
    if (gotoOpts) gotoOpts.addEventListener("click", () => switchTab("opts"));
    const gotoStats = $("#btn-goto-stats");
    if (gotoStats) gotoStats.addEventListener("click", () => switchTab("stats"));
  }

  // 6) 弹窗
  let _modalClose = null;

  function openModal(text) {
    if (_modalClose) _modalClose(false);

    const modal = $("#modal");
    const body = $("#modal-body");
    const btnOk = $("#modal-ok");
    const btnCancel = $("#modal-cancel");

    if (!modal || !body || !btnOk || !btnCancel) {
      return Promise.resolve(false);
    }

    body.textContent = String(text || "");
    modal.hidden = false;

    return new Promise((resolve) => {
      function cleanup(result) {
        modal.hidden = true;
        btnOk.removeEventListener("click", onOk);
        btnCancel.removeEventListener("click", onCancel);
        modal.removeEventListener("click", onBackdrop);
        document.removeEventListener("keydown", onKey);
        _modalClose = null;
        resolve(result);
      }
      function onOk() { cleanup(true); }
      function onCancel() { cleanup(false); }
      function onBackdrop(e) {
        if (e.target === modal) cleanup(false);
      }
      function onKey(e) {
        if (e.key === "Escape") {
          e.preventDefault();
          cleanup(false);
        } else if (e.key === "Enter") {
          e.preventDefault();
          cleanup(true);
        }
      }

      _modalClose = cleanup;
      btnOk.addEventListener("click", onOk);
      btnCancel.addEventListener("click", onCancel);
      modal.addEventListener("click", onBackdrop);
      document.addEventListener("keydown", onKey);
      btnOk.focus();
    });
  }

  // 7) 日志视图
  function isAtBottom(el) {
    return el.scrollHeight - el.scrollTop - el.clientHeight < SCROLL_STICK_PX;
  }

  function scrollLogToBottom() {
    const el = $("#log");
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }

  function matchLogFilter(line, kw) {
    if (!kw) return true;
    return String(line).toLowerCase().includes(kw);
  }

  function renderLog() {
    const el = $("#log");
    if (!el) return;
    const kw = S.filter.trim().toLowerCase();
    const lines = kw
      ? S.logLines.filter((line) => matchLogFilter(line, kw))
      : S.logLines;
    el.textContent = lines.length ? lines.join("\n") + "\n" : "";
    if (S.follow && S.tab === "log") {
      scrollLogToBottom();
    }
  }

  function appendLogLines(newLines) {
    const el = $("#log");
    for (let i = 0; i < newLines.length; i++) {
      S.logLines.push(String(newLines[i]));
    }

    if (S.logLines.length > LOG_MAX) {
      S.logLines = S.logLines.slice(-LOG_MAX);
      renderLog();
      return;
    }

    if (!el) return;
    const kw = S.filter.trim().toLowerCase();
    const matched = kw
      ? newLines.filter((line) => matchLogFilter(line, kw))
      : newLines;

    if (matched.length > 0) {
      el.appendChild(document.createTextNode(matched.join("\n") + "\n"));
      if (S.follow && S.tab === "log") {
        scrollLogToBottom();
      }
    }
  }

  function bindLogControls() {
    const logEl = $("#log");
    const filterEl = $("#log-filter");
    const autoEl = $("#log-autoscroll");
    const clearBtn = $("#btn-log-clear");

    if (logEl) {
      logEl.addEventListener("scroll", () => {
        if (S.tab !== "log" || logEl.scrollHeight <= logEl.clientHeight) return;
        const stick = isAtBottom(logEl);
        if (S.follow !== stick) {
          S.follow = stick;
          if (autoEl) autoEl.checked = stick;
        }
      });
    }

    if (filterEl) {
      filterEl.addEventListener("input", () => {
        S.filter = filterEl.value;
        renderLog();
      });
    }

    if (autoEl) {
      autoEl.checked = S.follow;
      autoEl.addEventListener("change", () => {
        S.follow = autoEl.checked;
        if (S.follow) scrollLogToBottom();
      });
    }

    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        S.logLines = [];
        if (logEl) logEl.textContent = "";
      });
    }
  }

  // 8) 启动引导
  async function loadMenu() {
    const data = await api("/api/menu");
    S.menu = data;

    if (data.app) {
      const appTitle = $("#app-title");
      if (appTitle && data.app.title) appTitle.textContent = data.app.title;
      if (data.app.title) document.title = data.app.title + " · 自动工具";
      const verEl = $("#app-version");
      if (verEl && data.app.version) verEl.textContent = "v" + data.app.version;
    }

    if (data.maze) {
      const mTitle = $("#maze-title");
      const mDesc = $("#maze-desc");
      if (mTitle && data.maze.title) mTitle.textContent = data.maze.title;
      if (mDesc && data.maze.desc) mDesc.textContent = data.maze.desc;
    }

    const firstBar = $("#first-run-bar");
    if (firstBar) {
      firstBar.hidden = !data.first_run;
    }

    if (data.accounts) {
      const accNameEl = $("#run-account-name");
      if (accNameEl) {
        const cur = (data.accounts.list || []).find((a) => a.file === data.accounts.current);
        accNameEl.textContent = cur ? cur.name : (data.accounts.current || "未选择");
      }
    }

    if (data.sim) {
      updateSimPill(data.sim);
    }

    renderOtherActions(data.other);
    renderOpts(data.maze);
    renderQueueSummary();
    renderAccounts(data.accounts);
    renderScanButtons(data.scan);
    renderSim(data.sim);
    return data;
  }

  function bindRunAndAppControls() {
    const btnFirstSkip = $("#btn-first-skip");
    if (btnFirstSkip) {
      btnFirstSkip.addEventListener("click", async () => {
        try {
          await api("/api/first_skip", { method: "POST" });
          const bar = $("#first-run-bar");
          if (bar) bar.hidden = true;
          if (S.menu) S.menu.first_run = false;
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    const btnStart = $("#btn-start");
    if (btnStart) {
      btnStart.addEventListener("click", async () => {
        try {
          const account = S.menu && S.menu.accounts ? S.menu.accounts.current : "";
          const res = await api("/api/run", {
            method: "POST",
            body: { key: "maze", opts: collectMazeOpts(), account },
          });
          if (res.ok === false) {
            toast(res.msg || "启动失败", "error");
          } else {
            schedulePoll(150);
          }
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    const btnStop = $("#btn-stop");
    if (btnStop) {
      btnStop.addEventListener("click", async () => {
        try {
          const res = await api("/api/stop", { method: "POST", body: { force: false } });
          if (res.ok === false) toast(res.msg || "停止失败", "error");
          else toast(res.msg || "已请求停止", "info");
          schedulePoll(150);
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    const btnForce = $("#btn-force");
    if (btnForce) {
      btnForce.addEventListener("click", async () => {
        const yes = await openModal("确定要强制结束当前任务吗？可能导致本局进度未保存。");
        if (!yes) return;
        try {
          const res = await api("/api/stop", { method: "POST", body: { force: true } });
          if (res.ok === false) toast(res.msg || "强制结束失败", "error");
          else toast(res.msg || "已强制结束", "warn");
          schedulePoll(150);
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    async function sendAskInput() {
      const input = $("#ask-text");
      if (!input) return;
      const text = input.value;
      try {
        const res = await api("/api/input", { method: "POST", body: { text } });
        if (res.ok === false) {
          toast(res.msg || "发送失败", "error");
        } else {
          input.value = "";
          schedulePoll(150);
        }
      } catch (err) {
        toast(err.message, "error");
      }
    }

    const askSend = $("#ask-send");
    const askText = $("#ask-text");
    if (askSend) askSend.addEventListener("click", sendAskInput);
    if (askText) {
      askText.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          sendAskInput();
        }
      });
    }

    async function handleRestart() {
      const yes = await openModal("确定要重启应用吗？正在跑的任务和模拟程序会先停下，窗口会自动重新打开。");
      if (!yes) return;
      try {
        await api("/api/restart", { method: "POST" });
        toast("正在重启应用，窗口稍后自动重新打开…", "info");
      } catch (err) {
        toast(err.message, "error");
      }
    }

    const btnBannerRestart = $("#btn-banner-restart");
    const btnAppRestart = $("#btn-app-restart");
    if (btnBannerRestart) btnBannerRestart.addEventListener("click", handleRestart);
    if (btnAppRestart) btnAppRestart.addEventListener("click", handleRestart);

    const btnQuit = $("#btn-app-quit");
    if (btnQuit) {
      btnQuit.addEventListener("click", async () => {
        const yes = await openModal("确定要退出应用吗？");
        if (!yes) return;
        try {
          await api("/api/quit", { method: "POST" });
          toast("应用已退出", "info");
          stopPoll();
          setTimeout(() => { try { window.close(); } catch (_) { /* 服务器会关窗口 */ } }, 120);
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    document.addEventListener("visibilitychange", () => {
      if (S.authDead) return;
      if (!document.hidden) {
        schedulePoll(100);
      } else {
        schedulePoll(POLL_HIDDEN_MS);
      }
    });

    window.addEventListener("pagehide", () => {
      if (navigator.sendBeacon) {
        navigator.sendBeacon(withToken("/api/bye"));
      }
    });
  }

  // 9) 初始化入口
  async function init() {
    bindNav();
    bindLogControls();
    bindRunAndAppControls();
    initPart2();

    try {
      await loadMenu();
    } catch (err) {
      if (!S.authDead) toast(err.message || "初始化菜单失败", "error");
    }

    // 支持 deep link：/?t=xxx#opts 直接落到那个页签（截图、排错都方便）
    const initial = (location.hash || "").replace("#", "").trim();
    switchTab(initial || "run");

    // 地址栏 #xxx 变了就跟着切（浏览器前进/后退、以及无头截图脚本改 hash 都靠它）
    window.addEventListener("hashchange", () => {
      const want = (location.hash || "").replace("#", "").trim();
      if (want && want !== S.tab) switchTab(want);
    });

    if (!S.authDead) {
      pollLoop();
    }
  }

  document.addEventListener("DOMContentLoaded", init);

// ==== 续 ====

// ============================================================================
  // 第二部分：选项、排队、账号练度、扫描、模拟程序、统计与收尾初始化
  // ============================================================================

  const OPT_GROUPS = [
    { id: "main", title: "常用设置" },
    { id: "pick", title: "选牌与策略" },
    { id: "reroll", title: "重随与刷新" },
    { id: "perf", title: "性能与速度" },
    { id: "dev", title: "开发与调试" },
  ];

  const SIM_OP_META = {
    download: { label: "下载安装", cls: "btn-primary" },
    restart: { label: "重启服务", cls: "btn-ghost" },
    sync: { label: "同步数据", cls: "btn-gold" },
    import: { label: "导入数据", cls: "btn-ghost" },
    import_open: { label: "打开导入目录", cls: "btn-ghost" },
    folder: { label: "打开程序目录", cls: "btn-ghost" },
    release: { label: "查看发布页", cls: "btn-ghost" },
  };

  S.opts = S.opts || {};

  let _queueSpec = null;
  let _saveResetTimer = null;
  let _simPending = false;
  let _simRefreshTimer = null;
  let _simActionsSig = "";
  let _lastResultSig = "";

  function setOptsDirty(dirty) {
    S.optsDirty = !!dirty;
    const tag = $("#opts-dirty-tag");
    if (tag) tag.hidden = !S.optsDirty;
    const hint = $("#opts-save-hint");
    if (hint) {
      hint.textContent = S.optsDirty
        ? "存在未保存的修改，请点击右侧按钮保存"
        : "所有修改将在保存后持久化生效";
    }
  }

  function fmtNum(val) {
    if (val === null || val === undefined || val === "") return "--";
    const n = Number(val);
    if (!Number.isFinite(n)) return String(val);
    return Number.isInteger(n) ? n.toLocaleString("zh-CN") : n.toFixed(1);
  }

  function getCurrentAccount() {
    return (S.menu && S.menu.accounts && S.menu.accounts.current) || "";
  }

  function getGuildList() {
    const raw = (S.menu && S.menu.maze && S.menu.maze.guilds) || [];
    return raw.map((g) => {
      if (typeof g === "string") return { value: g, label: g };
      if (Array.isArray(g)) return { value: String(g[0]), label: String(g[1] ?? g[0]) };
      if (g && typeof g === "object") {
        const v = g.value ?? g.id ?? g.key ?? g.name ?? "";
        const l = g.label ?? g.name ?? v;
        return { value: String(v), label: String(l) };
      }
      return { value: String(g), label: String(g) };
    });
  }

  function normalizeQueue(raw) {
    if (!Array.isArray(raw)) return [];
    const out = [];
    for (const row of raw) {
      if (Array.isArray(row) && row.length >= 1) {
        const guild = String(row[0] ?? "");
        const runs = Math.max(1, parseInt(row[1], 10) || 1);
        if (guild) out.push([guild, runs]);
      } else if (row && typeof row === "object") {
        const guild = String(row.guild ?? row.name ?? "");
        const runs = Math.max(1, parseInt(row.runs ?? row.count, 10) || 1);
        if (guild) out.push([guild, runs]);
      }
    }
    return out;
  }

  // 带输入框的弹窗（复用第一部分 #modal 与 openModal）
  async function promptModal(title, initialValue, maxLen) {
    const promise = openModal(title);
    const body = $("#modal-body");
    if (!body) return null;

    const wrap = document.createElement("div");
    wrap.className = "modal-input-wrap";
    wrap.style.marginTop = "12px";

    const input = document.createElement("input");
    input.type = "text";
    input.className = "input";
    input.style.width = "100%";
    input.value = initialValue || "";
    input.placeholder = "请输入名称…";
    input.autocomplete = "off";
    if (maxLen && maxLen > 0) input.maxLength = maxLen;

    wrap.appendChild(input);
    body.appendChild(wrap);
    input.focus();
    input.select();

    const confirmed = await promise;
    if (!confirmed) return null;
    return input.value.trim();
  }

  // --------------------------------------------------------------------------
  // 1) 选项面板 renderOpts(specs / maze)
  // --------------------------------------------------------------------------
  function syncOptsFromMaze(maze, specs) {
    // 后端 /api/menu 的每个 spec 自己带 value（就是已保存的值）。
    // 这里以前读的是 maze.values / maze.opts / maze.prefs —— 后端从来不发这几个键，
    // 于是每次打开界面都回落到 sp.default，点「保存」就把默认值写回磁盘：
    // 用户的公会排队/选项就是这样被清空的。
    const saved = {};
    if (maze && maze.values && typeof maze.values === "object") Object.assign(saved, maze.values);
    if (maze && maze.opts && typeof maze.opts === "object") Object.assign(saved, maze.opts);
    for (const sp of specs) {
      if (sp && sp.key && sp.value !== undefined) saved[sp.key] = sp.value;
    }
    const base = S.optsDirty && S.optsDraft ? S.optsDraft : {};
    const next = Object.assign({}, saved, base);

    for (const sp of specs) {
      if (!sp || !sp.key) continue;
      if (next[sp.key] === undefined) {
        if (sp.default !== undefined) {
          next[sp.key] = sp.kind === "queue" ? normalizeQueue(sp.default) : sp.default;
        } else if (sp.kind === "bool") {
          next[sp.key] = false;
        } else if (sp.kind === "int") {
          next[sp.key] = typeof sp.lo === "number" ? sp.lo : 0;
        } else if (sp.kind === "queue") {
          next[sp.key] = [];
        } else {
          next[sp.key] = "";
        }
      } else if (sp.kind === "queue") {
        next[sp.key] = normalizeQueue(next[sp.key]);
      }
    }

    S.opts = next;
    S.optsDraft = next;
  }

  function createOptControl(spec) {
    const key = spec.key;
    const curVal = S.opts[key];

    if (spec.kind === "bool") {
      const label = document.createElement("label");
      label.className = "switch";
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = Boolean(curVal);
      input.addEventListener("change", () => {
        S.opts[key] = input.checked;
        setOptsDirty(true);
      });
      const slider = document.createElement("span");
      slider.className = "switch-slider";
      label.appendChild(input);
      label.appendChild(slider);
      return label;
    }

    if (spec.kind === "int") {
      const input = document.createElement("input");
      input.type = "number";
      input.className = "input input-sm opt-num";
      if (typeof spec.lo === "number") input.min = String(spec.lo);
      if (typeof spec.hi === "number") input.max = String(spec.hi);
      if (typeof spec.step === "number") input.step = String(spec.step);
      input.value = curVal !== undefined && curVal !== null ? String(curVal) : "0";

      const commit = () => {
        let n = parseInt(input.value, 10);
        if (!Number.isFinite(n)) {
          n = typeof spec.default === "number" ? spec.default : (typeof spec.lo === "number" ? spec.lo : 0);
        }
        if (typeof spec.lo === "number" && n < spec.lo) n = spec.lo;
        if (typeof spec.hi === "number" && n > spec.hi) n = spec.hi;
        input.value = String(n);
        S.opts[key] = n;
        setOptsDirty(true);
      };

      input.addEventListener("change", commit);
      input.addEventListener("input", () => {
        const n = parseInt(input.value, 10);
        if (Number.isFinite(n)) {
          S.opts[key] = n;
          setOptsDirty(true);
        }
      });
      return input;
    }

    if (spec.kind === "choice") {
      const select = document.createElement("select");
      select.className = "input input-sm opt-select";
      const choices = Array.isArray(spec.choices) ? spec.choices : [];
      const valMap = new Map();

      for (const ch of choices) {
        let rawVal;
        let text;
        if (Array.isArray(ch)) {
          rawVal = ch[0];
          text = ch[1] !== undefined ? String(ch[1]) : String(ch[0]);
        } else if (ch && typeof ch === "object") {
          rawVal = ch.value ?? ch.key ?? ch.id ?? "";
          text = String(ch.label ?? ch.title ?? rawVal);
        } else {
          rawVal = ch;
          text = String(ch);
        }
        const opt = document.createElement("option");
        opt.value = String(rawVal);
        opt.textContent = text;
        valMap.set(opt.value, rawVal);
        select.appendChild(opt);
      }

      if (curVal !== undefined && curVal !== null) {
        select.value = String(curVal);
      }

      select.addEventListener("change", () => {
        S.opts[key] = valMap.has(select.value) ? valMap.get(select.value) : select.value;
        setOptsDirty(true);
      });
      return select;
    }

    // 兜底文本输入
    const input = document.createElement("input");
    input.type = "text";
    input.className = "input input-sm";
    input.value = curVal != null ? String(curVal) : "";
    input.addEventListener("input", () => {
      S.opts[key] = input.value;
      setOptsDirty(true);
    });
    return input;
  }

  function renderOpts(mazeOrSpecs) {
    const container = $("#opts");
    if (!container) return;

    const isArray = Array.isArray(mazeOrSpecs);
    const maze = isArray ? ((S.menu && S.menu.maze) || {}) : (mazeOrSpecs || {});
    const specs = isArray ? mazeOrSpecs : (Array.isArray(maze.specs) ? maze.specs : []);

    syncOptsFromMaze(maze, specs);
    container.innerHTML = "";

    // 独立排队表区域
    _queueSpec = specs.find((sp) => sp && sp.kind === "queue") || {
      key: "queue",
      kind: "queue",
      label: "公会排队",
      note: "按顺序执行所选公会及对应局数",
    };
    const queueHost = document.createElement("div");
    queueHost.id = "opts-queue";
    container.appendChild(queueHost);
    renderQueue(_queueSpec, queueHost);

    // 按 group 分组（跳过 queue）
    const grouped = new Map();
    for (const g of OPT_GROUPS) grouped.set(g.id, []);

    for (const sp of specs) {
      if (!sp || !sp.key || sp.kind === "queue") continue;
      const gid = sp.group || "main";
      if (!grouped.has(gid)) grouped.set(gid, []);
      grouped.get(gid).push(sp);
    }

    const groupTitleMap = new Map(OPT_GROUPS.map((g) => [g.id, g.title]));

    for (const [gid, list] of grouped.entries()) {
      if (!list.length) continue;

      const card = document.createElement("div");
      card.className = "card opt-group";
      card.dataset.group = gid;

      const head = document.createElement("div");
      head.className = "card-head";
      const h2 = document.createElement("h2");
      h2.textContent = groupTitleMap.get(gid) || gid;
      head.appendChild(h2);
      card.appendChild(head);

      const body = document.createElement("div");
      body.className = "opt-list";

      for (const sp of list) {
        const row = document.createElement("div");
        row.className = "opt-row";

        const info = document.createElement("div");
        info.className = "opt-info";

        const titleLine = document.createElement("div");
        titleLine.className = "opt-label";
        titleLine.textContent = sp.label || sp.key;
        // 说明统一走下面的 .opt-note 常显，不再额外挂「?」悬浮，避免同一段文字出现两次
        info.appendChild(titleLine);

        if (sp.note) {
          const noteEl = document.createElement("div");
          noteEl.className = "opt-note muted";
          noteEl.textContent = sp.note;
          info.appendChild(noteEl);
        }

        const ctrl = document.createElement("div");
        ctrl.className = "opt-control";
        ctrl.appendChild(createOptControl(sp));

        row.appendChild(info);
        row.appendChild(ctrl);
        body.appendChild(row);
      }

      card.appendChild(body);
      container.appendChild(card);
    }
  }

  // --------------------------------------------------------------------------
  // 2) 排队表 renderQueue(spec) & 摘要 renderQueueSummary() & collectMazeOpts()
  // --------------------------------------------------------------------------
  function renderQueue(spec, hostEl) {
    const host = hostEl || $("#opts-queue") || $("#opts");
    if (!host) return;
    if (spec) _queueSpec = spec;

    const qKey = (_queueSpec && _queueSpec.key) || "queue";
    const guilds = getGuildList();
    let rows = normalizeQueue(S.opts[qKey]);
    S.opts[qKey] = rows;

    host.innerHTML = "";

    const card = document.createElement("div");
    card.className = "card opt-group queue-card";

    const head = document.createElement("div");
    head.className = "card-head";

    const headLeft = document.createElement("div");
    const h2 = document.createElement("h2");
    h2.textContent = (_queueSpec && _queueSpec.label) || "公会排队";
    headLeft.appendChild(h2);
    if (_queueSpec && _queueSpec.note) {
      const sub = document.createElement("div");
      sub.className = "muted opt-note";
      sub.textContent = _queueSpec.note;
      headLeft.appendChild(sub);
    }

    const btnAdd = document.createElement("button");
    btnAdd.type = "button";
    btnAdd.className = "btn btn-ghost btn-sm";
    btnAdd.textContent = "+ 添加排队";
    btnAdd.addEventListener("click", () => {
      const defaultGuild = guilds.length ? guilds[0].value : "";
      if (!defaultGuild) {
        toast("暂无可选公会", "warn");
        return;
      }
      rows = normalizeQueue(S.opts[qKey]);
      rows.push([defaultGuild, 1]);
      S.opts[qKey] = rows;
      setOptsDirty(true);
      renderQueue(_queueSpec, host);
      renderQueueSummary();
    });

    head.appendChild(headLeft);
    head.appendChild(btnAdd);
    card.appendChild(head);

    const listEl = document.createElement("div");
    listEl.className = "queue-list";

    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state muted";
      empty.textContent = "尚未添加排队公会，点击右上角「+ 添加排队」开始配置";
      listEl.appendChild(empty);
    } else {
      rows.forEach((pair, idx) => {
        const row = document.createElement("div");
        row.className = "queue-row";

        const idxSpan = document.createElement("span");
        idxSpan.className = "queue-idx muted mono";
        idxSpan.textContent = `#${idx + 1}`;

        const select = document.createElement("select");
        select.className = "input input-sm queue-guild";
        let matched = false;
        for (const g of guilds) {
          const opt = document.createElement("option");
          opt.value = g.value;
          opt.textContent = g.label;
          if (g.value === pair[0]) matched = true;
          select.appendChild(opt);
        }
        if (!matched && pair[0]) {
          const opt = document.createElement("option");
          opt.value = pair[0];
          opt.textContent = pair[0];
          select.appendChild(opt);
        }
        select.value = pair[0];

        const runsInput = document.createElement("input");
        runsInput.type = "number";
        runsInput.className = "input input-sm queue-runs";
        runsInput.min = "1";
        runsInput.max = "999";
        runsInput.value = String(pair[1] || 1);

        const unit = document.createElement("span");
        unit.className = "muted";
        unit.textContent = "局";

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-ghost btn-sm queue-del";
        delBtn.textContent = "删除";

        const writeBack = () => {
          const r = Math.max(1, Math.min(999, parseInt(runsInput.value, 10) || 1));
          runsInput.value = String(r);
          S.opts[qKey][idx] = [select.value, r];
          setOptsDirty(true);
          renderQueueSummary();
        };

        select.addEventListener("change", writeBack);
        runsInput.addEventListener("change", writeBack);
        runsInput.addEventListener("input", () => {
          const r = parseInt(runsInput.value, 10);
          if (Number.isFinite(r) && r >= 1) {
            S.opts[qKey][idx] = [select.value, r];
            setOptsDirty(true);
            renderQueueSummary();
          }
        });

        delBtn.addEventListener("click", () => {
          const cur = normalizeQueue(S.opts[qKey]);
          cur.splice(idx, 1);
          S.opts[qKey] = cur;
          setOptsDirty(true);
          renderQueue(_queueSpec, host);
          renderQueueSummary();
        });

        row.appendChild(idxSpan);
        row.appendChild(select);
        row.appendChild(runsInput);
        row.appendChild(unit);
        row.appendChild(delBtn);
        listEl.appendChild(row);
      });
    }

    card.appendChild(listEl);
    host.appendChild(card);
  }

  function collectMazeOpts() {
    const out = Object.assign({}, S.opts);
    const qKey = (_queueSpec && _queueSpec.key) || "queue";
    if (out[qKey] !== undefined) {
      out[qKey] = normalizeQueue(out[qKey]);
    }
    return out;
  }

  function renderQueueSummary() {
    const el = $("#run-queue-summary");
    if (!el) return;

    const qKey = (_queueSpec && _queueSpec.key) || "queue";
    const rows = normalizeQueue(S.opts[qKey]);
    const guilds = new Map(getGuildList().map((g) => [g.value, g.label]));

    el.innerHTML = "";
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state muted";
      empty.textContent = "尚未配置排队公会，请点击右上角「编辑排队」添加";
      el.appendChild(empty);
      return;
    }

    let total = 0;
    const list = document.createElement("div");
    list.className = "queue-chips";
    for (const [guild, runs] of rows) {
      total += runs;
      const chip = document.createElement("div");
      chip.className = "queue-chip";
      const nameSpan = document.createElement("span");
      nameSpan.className = "queue-chip-name";
      nameSpan.textContent = guilds.get(guild) || guild;
      const cntSpan = document.createElement("span");
      cntSpan.className = "queue-chip-runs mono";
      cntSpan.textContent = `× ${runs} 局`;
      chip.appendChild(nameSpan);
      chip.appendChild(cntSpan);
      list.appendChild(chip);
    }

    const foot = document.createElement("div");
    foot.className = "queue-total muted";
    foot.textContent = `共 ${rows.length} 个公会，合计 ${total} 局`;

    el.appendChild(list);
    el.appendChild(foot);
  }

  function renderLastResult(last) {
    const el = $("#run-last-result");
    if (!el) return;

    const sig = last ? JSON.stringify(last) : "";
    if (sig === _lastResultSig && el.childNodes.length) return;
    _lastResultSig = sig;
    el.innerHTML = "";

    if (!last || typeof last !== "object" || !Object.keys(last).length) {
      const empty = document.createElement("div");
      empty.className = "empty-state muted";
      empty.textContent = "暂无最近运行记录";
      el.appendChild(empty);
      return;
    }

    const head = document.createElement("div");
    head.className = "last-head";

    const nameEl = document.createElement("strong");
    nameEl.textContent = last.name || last.title || last.key || "上次任务";

    const pill = document.createElement("span");
    const ok = last.ok !== false && last.status !== "error" && last.status !== "failed";
    pill.className = "state-pill " + (ok ? "is-running" : "is-warn");
    pill.textContent = last.status_text || (ok ? "已完成" : "异常结束");

    head.appendChild(nameEl);
    head.appendChild(pill);
    el.appendChild(head);

    const detail = last.summary || last.note || last.msg || last.desc;
    if (detail) {
      const p = document.createElement("div");
      p.className = "last-desc muted";
      p.textContent = String(detail);
      el.appendChild(p);
    }

    const metaParts = [];
    if (last.score !== undefined && last.score !== null) metaParts.push(`得分 ${fmtNum(last.score)}`);
    if (last.seconds !== undefined && last.seconds !== null) metaParts.push(`耗时 ${fmtDuration(last.seconds)}`);
    if (last.time || last.at) metaParts.push(String(last.time || last.at));
    if (metaParts.length) {
      const meta = document.createElement("div");
      meta.className = "last-meta muted mono";
      meta.textContent = metaParts.join(" · ");
      el.appendChild(meta);
    }
  }

  // --------------------------------------------------------------------------
  // 3) 保存选项 #btn-save
  // --------------------------------------------------------------------------
  function bindSaveButton() {
    const btnSave = $("#btn-save");
    if (!btnSave) return;

    btnSave.addEventListener("click", async () => {
      if (btnSave.disabled) return;
      const origText = btnSave.dataset.origText || btnSave.textContent || "保存选项";
      btnSave.dataset.origText = origText;
      btnSave.disabled = true;

      try {
        const res = await api("/api/prefs", {
          method: "POST",
          body: { maze: collectMazeOpts() },
        });
        if (res.ok === false) {
          toast(res.msg || "保存失败", "error");
          btnSave.disabled = false;
          return;
        }
        setOptsDirty(false);
        renderQueueSummary();
        btnSave.textContent = "已保存";
        if (_saveResetTimer) clearTimeout(_saveResetTimer);
        _saveResetTimer = setTimeout(() => {
          btnSave.textContent = origText;
          btnSave.disabled = false;
        }, 1500);
      } catch (err) {
        toast(err.message || "保存选项失败", "error");
        btnSave.disabled = false;
      }
    });
  }

  // --------------------------------------------------------------------------
  // 5) 练度与账号管理 renderAccounts(accounts)
  // --------------------------------------------------------------------------
  function renderAccounts(accounts) {
    const container = $("#accounts");
    const metaEl = $("#account-meta");
    if (!container) return;

    container.innerHTML = "";
    const acc = accounts || {};
    const list = Array.isArray(acc.list) ? acc.list : [];
    const current = acc.current || "";
    const nameMax = Number(acc.name_max) || 24;

    if (metaEl) {
      metaEl.textContent = `共 ${list.length} 个账号`;
    }

    const toolbar = document.createElement("div");
    toolbar.className = "account-toolbar";

    const btnNew = document.createElement("button");
    btnNew.type = "button";
    btnNew.className = "btn btn-primary btn-sm";
    btnNew.textContent = "+ 新建账号";
    btnNew.addEventListener("click", async () => {
      const name = await promptModal("新建账号名称", "", nameMax);
      if (name === null) return;
      if (!name) {
        toast("账号名称不能为空", "warn");
        return;
      }
      try {
        const res = await api("/api/accounts", {
          method: "POST",
          body: { op: "new", name },
        });
        if (res.ok === false) toast(res.msg || "新建失败", "error");
        else {
          toast("已新建账号", "info");
          await loadMenu();
        }
      } catch (err) {
        toast(err.message || "新建账号失败", "error");
      }
    });
    toolbar.appendChild(btnNew);
    container.appendChild(toolbar);

    if (!list.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state muted";
      empty.textContent = "暂无账号数据，请点击「+ 新建账号」创建";
      container.appendChild(empty);
      return;
    }

    const listEl = document.createElement("div");
    listEl.className = "account-list";

    for (const item of list) {
      const isCur = item.file === current;
      const row = document.createElement("div");
      row.className = "account-item" + (isCur ? " is-current" : "");

      const main = document.createElement("div");
      main.className = "account-main";

      const titleLine = document.createElement("div");
      titleLine.className = "account-title";

      const nameSpan = document.createElement("strong");
      nameSpan.className = "account-name";
      nameSpan.textContent = item.name || item.file || "未命名";
      titleLine.appendChild(nameSpan);

      if (isCur) {
        const badge = document.createElement("span");
        badge.className = "state-pill is-running";
        badge.textContent = "当前";
        titleLine.appendChild(badge);
      }

      const subParts = [];
      const count = item.chars ?? item.count ?? item.characters ?? item.num;
      if (count !== undefined && count !== null) subParts.push(`${count} 名角色`);
      const scanTime = item.scanned ?? item.updated ?? item.time ?? item.mtime;
      subParts.push(scanTime ? `扫描：${scanTime}` : "尚未扫描");

      const subLine = document.createElement("div");
      subLine.className = "account-sub muted";
      subLine.textContent = subParts.join(" · ");

      main.appendChild(titleLine);
      main.appendChild(subLine);

      row.addEventListener("click", async () => {
        if (isCur) return;
        try {
          const res = await api("/api/accounts", {
            method: "POST",
            body: { op: "select", file: item.file },
          });
          if (res.ok === false) toast(res.msg || "切换账号失败", "error");
          else {
            toast(`已切换至「${item.name || item.file}」`, "info");
            await loadMenu();
          }
        } catch (err) {
          toast(err.message || "切换账号失败", "error");
        }
      });

      const ops = document.createElement("div");
      ops.className = "account-ops";

      const btnRename = document.createElement("button");
      btnRename.type = "button";
      btnRename.className = "btn btn-ghost btn-sm";
      btnRename.textContent = "改名";
      btnRename.addEventListener("click", async (e) => {
        e.stopPropagation();
        const name = await promptModal("修改账号名称", item.name || "", nameMax);
        if (name === null) return;
        if (!name) {
          toast("账号名称不能为空", "warn");
          return;
        }
        try {
          const res = await api("/api/accounts", {
            method: "POST",
            body: { op: "rename", file: item.file, name },
          });
          if (res.ok === false) toast(res.msg || "改名失败", "error");
          else {
            toast("已修改账号名称", "info");
            await loadMenu();
          }
        } catch (err) {
          toast(err.message || "改名失败", "error");
        }
      });

      const btnDel = document.createElement("button");
      btnDel.type = "button";
      btnDel.className = "btn btn-ghost btn-sm";
      btnDel.textContent = "删除";
      btnDel.addEventListener("click", async (e) => {
        e.stopPropagation();
        const yes = await openModal(`确定要删除账号「${item.name || item.file}」及其练度记录吗？`);
        if (!yes) return;
        try {
          const res = await api("/api/accounts", {
            method: "POST",
            body: { op: "delete", file: item.file },
          });
          if (res.ok === false) toast(res.msg || "删除失败", "error");
          else {
            toast("已删除账号", "info");
            await loadMenu();
          }
        } catch (err) {
          toast(err.message || "删除失败", "error");
        }
      });

      ops.appendChild(btnRename);
      ops.appendChild(btnDel);

      row.appendChild(main);
      row.appendChild(ops);
      listEl.appendChild(row);
    }

    container.appendChild(listEl);
  }

  // --------------------------------------------------------------------------
  // 6) 扫描与其它功能 renderScanButtons / renderOtherActions
  // --------------------------------------------------------------------------
  async function runMenuAction(item) {
    if (!item || !item.key) return;
    if (item.confirm) {
      const msg = typeof item.confirm === "string"
        ? item.confirm
        : `确定要执行「${item.title || item.key}」吗？`;
      const yes = await openModal(msg);
      if (!yes) return;
    }

    try {
      const res = await api("/api/run", {
        method: "POST",
        body: {
          key: item.key,
          opts: null,
          account: getCurrentAccount(),
        },
      });
      if (res.ok === false) {
        toast(res.msg || "启动失败", "error");
      } else {
        toast(`已启动：${item.title || item.key}`, "info");
        schedulePoll(150);
      }
    } catch (err) {
      toast(err.message || "请求失败", "error");
    }
  }

  function renderScanButtons(scanList) {
    const container = $("#scan-buttons");
    if (!container) return;
    container.innerHTML = "";

    const items = Array.isArray(scanList) ? scanList : [];
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state muted";
      empty.textContent = "暂无可用扫描功能";
      container.appendChild(empty);
      return;
    }

    for (const item of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "scan-card";
      if (item.disabled) btn.disabled = true;

      const head = document.createElement("div");
      head.className = "scan-card-head";

      const title = document.createElement("strong");
      title.className = "scan-title";
      title.textContent = item.title || item.key;
      head.appendChild(title);

      if (item.sim) {
        const tag = document.createElement("span");
        tag.className = "fact-chip";
        tag.textContent = typeof item.sim === "string" ? item.sim : "需模拟程序";
        head.appendChild(tag);
      }

      btn.appendChild(head);

      if (item.desc) {
        const desc = document.createElement("div");
        desc.className = "scan-desc muted";
        desc.textContent = item.desc;
        btn.appendChild(desc);
      }

      btn.addEventListener("click", () => runMenuAction(item));
      container.appendChild(btn);
    }
  }

  function renderOtherActions(otherList) {
    const container = $("#other-actions");
    if (!container) return;
    container.innerHTML = "";

    const items = Array.isArray(otherList) ? otherList : [];
    for (const item of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-ghost btn-sm";
      btn.textContent = item.title || item.key;
      if (item.desc) btn.title = item.desc;
      if (item.disabled) btn.disabled = true;
      btn.addEventListener("click", () => runMenuAction(item));
      container.appendChild(btn);
    }
  }

  // --------------------------------------------------------------------------
  // 7) 模拟程序 renderSim(sim)
  // --------------------------------------------------------------------------
  function scheduleSimMenuRefresh() {
    if (_simRefreshTimer) clearTimeout(_simRefreshTimer);
    _simRefreshTimer = setTimeout(() => {
      _simRefreshTimer = null;
      if (!S.authDead) {
        loadMenu().catch(() => {});
      }
    }, 1800);
  }

  async function triggerSimOp(op) {
    if (_simPending) return;
    _simPending = true;
    renderSim((S.state && S.state.sim) || (S.menu && S.menu.sim) || { state: "busy" });

    try {
      const res = await api("/api/sim", {
        method: "POST",
        body: { op },
      });
      if (res.ok === false) {
        toast(res.msg || "操作失败", "error");
      } else if (res.msg) {
        toast(res.msg, "info");
      } else {
        const meta = SIM_OP_META[op];
        toast(`已执行：${meta ? meta.label : op}`, "info");
      }
      schedulePoll(200);
      scheduleSimMenuRefresh();
    } catch (err) {
      toast(err.message || "模拟程序操作失败", "error");
    } finally {
      _simPending = false;
      renderSim((S.state && S.state.sim) || (S.menu && S.menu.sim) || {});
    }
  }

  function renderSim(sim) {
    const card = $("#sim-card");
    if (!card || !sim) return;

    const badge = $("#sim-badge");
    const dataTime = $("#sim-data-time");
    const textEl = $("#sim-text");
    const actionsEl = $("#sim-actions");

    const state = sim.state || "idle";
    const busy = state === "busy" || state === "模拟正在准备" || _simPending;

    card.dataset.state = state;

    const bInfo = simStateInfo(state);

    if (badge) {
      badge.className = "state-pill " + bInfo.cls;
      badge.textContent = bInfo.text;
    }

    if (dataTime) {
      const metaParts = [];
      if (sim.version) metaParts.push(`版本 ${sim.version}`);
      if (sim.data) metaParts.push(`数据 ${sim.data}`);
      dataTime.textContent = metaParts.join(" · ");
    }

    if (textEl) {
      // 后端的一句话以状态开头（"在: PCRCalculator 2.11.1, 热身好了"），换成中文更顺口
      let line = sim.text || (busy ? "正在处理模拟程序操作…" : "模拟程序状态已更新");
      line = line.replace(/^在\s*[:：]\s*/, "就绪：").replace(/^没接模拟\s*[:：]?\s*/, "未连接：")
                 .replace(/^模拟正在准备\s*[:：]?\s*/, "准备中：");
      textEl.textContent = line;
    }

    if (!actionsEl) return;

    // 决定展示的操作按钮列表
    let ops;
    if (Array.isArray(sim.ops) && sim.ops.length) {
      ops = sim.ops;
    } else if (Array.isArray(sim.actions) && sim.actions.length) {
      ops = sim.actions;
    } else {
      ops = ["download", "restart", "sync", "import", "import_open", "folder", "release"];
    }

    const sig = JSON.stringify({ ops, busy, state });
    if (sig === _simActionsSig && actionsEl.childNodes.length) return;
    _simActionsSig = sig;
    actionsEl.innerHTML = "";

    for (const item of ops) {
      const op = typeof item === "string" ? item : (item.op || item.key);
      if (!op) continue;
      const meta = SIM_OP_META[op] || { label: op, cls: "btn-ghost" };
      const label = (typeof item === "object" && item.label) ? item.label : meta.label;
      const disabled = busy || Boolean(typeof item === "object" && item.disabled);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm " + (op === "download" && state === "missing" ? "btn-primary" : meta.cls);
      btn.textContent = label;
      btn.disabled = disabled;
      if (disabled) btn.title = busy ? "模拟程序正在准备，稍候再试" : "现在不可用";
      else btn.title = "";
      btn.addEventListener("click", () => triggerSimOp(op));
      actionsEl.appendChild(btn);
    }
  }

  // --------------------------------------------------------------------------
  // 8) 统计 loadStats() / renderStats(data)
  // --------------------------------------------------------------------------
  function renderStats(data) {
    const guildsBody = $("#stats-guilds");
    const runsBody = $("#stats-runs");
    const d = data || {};

    if (guildsBody) {
      guildsBody.innerHTML = "";
      const guilds = Array.isArray(d.guilds) ? d.guilds : [];
      if (!guilds.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 5;
        td.className = "muted empty-cell";
        td.textContent = "暂无公会成绩记录";
        tr.appendChild(td);
        guildsBody.appendChild(tr);
      } else {
        for (const g of guilds) {
          const tr = document.createElement("tr");

          const tdGuild = document.createElement("td");
          tdGuild.textContent = g.guild || g.name || "--";

          const tdBest = document.createElement("td");
          tdBest.className = "num mono";
          tdBest.textContent = fmtNum(g.best ?? g.max);

          const tdAvg = document.createElement("td");
          tdAvg.className = "num mono";
          tdAvg.textContent = fmtNum(g.avg ?? g.mean);

          const tdRuns = document.createElement("td");
          tdRuns.className = "num mono";
          tdRuns.textContent = fmtNum(g.runs ?? g.count ?? 0);

          const tdExtra = document.createElement("td");
          tdExtra.className = "num mono";
          if (g.minutes !== undefined && g.minutes !== null) {
            tdExtra.textContent = `${Number(g.minutes).toFixed(1)} 分钟`;
          } else if (g.avg_min !== undefined && g.avg_min !== null) {
            tdExtra.textContent = `${Number(g.avg_min).toFixed(1)} 分钟`;
          } else {
            tdExtra.textContent = g.last || g.time || g.updated || "--";
          }

          tr.appendChild(tdGuild);
          tr.appendChild(tdBest);
          tr.appendChild(tdAvg);
          tr.appendChild(tdRuns);
          tr.appendChild(tdExtra);
          guildsBody.appendChild(tr);
        }
      }
    }

    if (runsBody) {
      runsBody.innerHTML = "";
      const runs = Array.isArray(d.runs) ? d.runs : [];
      if (!runs.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 5;
        td.className = "muted empty-cell";
        td.textContent = "暂无运行历史记录";
        tr.appendChild(td);
        runsBody.appendChild(tr);
      } else {
        for (const r of runs) {
          const tr = document.createElement("tr");

          const tdTime = document.createElement("td");
          tdTime.className = "mono";
          tdTime.textContent = r.time || r.at || r.ts || "--";

          const tdName = document.createElement("td");
          tdName.textContent = r.name || r.title || r.key || "--";

          const tdDur = document.createElement("td");
          tdDur.className = "num mono";
          if (r.duration !== undefined && r.duration !== null) {
            tdDur.textContent = typeof r.duration === "number" ? fmtDuration(r.duration) : String(r.duration);
          } else if (r.seconds !== undefined && r.seconds !== null) {
            tdDur.textContent = fmtDuration(r.seconds);
          } else if (r.minutes !== undefined && r.minutes !== null) {
            tdDur.textContent = `${Number(r.minutes).toFixed(1)} 分`;
          } else {
            tdDur.textContent = "--";
          }

          const tdDesc = document.createElement("td");
          tdDesc.textContent =
            r.note || r.desc || r.summary || r.result ||
            (r.ok === true ? "完成" : r.ok === false ? "失败" : "--");

          const tdScore = document.createElement("td");
          tdScore.className = "num mono";
          tdScore.textContent = fmtNum(r.score);

          tr.appendChild(tdTime);
          tr.appendChild(tdName);
          tr.appendChild(tdDur);
          tr.appendChild(tdDesc);
          tr.appendChild(tdScore);
          runsBody.appendChild(tr);
        }
      }
    }
  }

  async function loadStats() {
    if (S.authDead) return;
    try {
      const data = await api("/api/stats");
      renderStats(data);
    } catch (err) {
      if (!S.authDead) toast(err.message || "加载战绩记录失败", "error");
    }
  }

  // 战绩记录：导出 / 导入 / 重置（战绩 = 公会成绩 data\learned\guilds.json + 运行历史 logs\runs\*.json）
  function statsExport() {
    const a = document.createElement("a");
    a.href = withToken("/api/stats/export");
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
    toast("正在导出战绩记录…");
  }

  async function statsImportFile(file) {
    if (!file) return;
    let pack = null;
    try {
      pack = JSON.parse(await file.text());
    } catch (err) {
      toast("这个文件读不出来（要选导出的那个 .json）", "error");
      return;
    }
    const sure = await openModal(
      "把这一份战绩记录合并进来？同一局不会重复计入：本机已有的保留，缺的补上。想清空后再导入，先点「重置战绩」。"
    );
    if (!sure) return;
    try {
      const res = await api("/api/stats/import", { body: { data: pack, mode: "merge" } });
      toast(res.msg || "已导入战绩记录", "ok");
      if (res.stats) renderStats(res.stats);
    } catch (err) {
      toast(err.message || "导入失败", "error");
    }
  }

  async function statsReset() {
    const sure = await openModal(
      "重置战绩记录？会清空「公会成绩」和「运行历史」，截图、账号、选项都不动；清空前自动备份到 logs\\stat-backups。"
    );
    if (!sure) return;
    try {
      const res = await api("/api/stats/reset", { body: { what: ["guilds", "runs"] } });
      toast(res.msg || "已重置战绩记录", "ok");
      if (res.stats) renderStats(res.stats);
    } catch (err) {
      toast(err.message || "重置失败", "error");
    }
  }


  // --------------------------------------------------------------------------
  // 11) 第二部分初始化入口（由第一部分 init() 调用）
  // --------------------------------------------------------------------------
  function initPart2() {
    bindSaveButton();

    const btnStatsRefresh = $("#btn-stats-refresh");
    if (btnStatsRefresh) {
      btnStatsRefresh.addEventListener("click", () => {
        loadStats();
      });
    }

    // 战绩记录：导出下载 / 选文件导入 / 确认后重置
    const btnStatsExport = $("#btn-stats-export");
    if (btnStatsExport) btnStatsExport.addEventListener("click", statsExport);

    const btnStatsReset = $("#btn-stats-reset");
    if (btnStatsReset) btnStatsReset.addEventListener("click", statsReset);

    const btnStatsImport = $("#btn-stats-import");
    const statsFile = $("#stats-import-file");
    if (btnStatsImport && statsFile) {
      btnStatsImport.addEventListener("click", () => {
        statsFile.value = "";
        statsFile.click();
      });
      statsFile.addEventListener("change", () => {
        const picked = statsFile.files && statsFile.files[0];
        if (picked) statsImportFile(picked);
      });
    }

    // 初始化空态占位，待 loadMenu / poll / stats 返回后自动覆盖
    renderLastResult(null);
    loadStats();
    initData();
  }
  // 13) 数据版本：跟随上游（GET /api/data；POST /api/data {op:"apply"|"derived"}）
  // --------------------------------------------------------------------------
  const dataUI = {};

  function dataPaint(d) {
    if (!dataUI.text) return;
    const data = d || {};
    if (data.available === false) {
      dataUI.badge.textContent = "不可用";
      dataUI.badge.className = "state-pill is-warn";
      dataUI.text.textContent = data.error || "找不到 tools/sync_upstream.py";
      return;
    }
    if (data.error) {
      dataUI.badge.textContent = "查不到";
      dataUI.badge.className = "state-pill is-warn";
      dataUI.text.textContent = data.error;
      return;
    }
    const behind = Number(data.behind || 0);
    if (behind) {
      dataUI.badge.textContent = "落后 " + behind + " 项";
      dataUI.badge.className = "state-pill is-warn";
    } else {
      dataUI.badge.textContent = "已是最新";
      dataUI.badge.className = "state-pill is-ok";
    }
    const lines = [];
    lines.push("上游最新：" + (data.tag || "?") + (data.at ? "（检查于 " + data.at + "）" : ""));
    lines.push(behind ? "要换的 " + behind + " 个文件：" + (data.behind_paths || []).join("、") : "事实数据全部一致。");
    if (data.code_drift) {
      lines.push("代码有 " + data.code_drift + " / " + (data.code_total || "?") + " 个文件和上游不同（我们自己改的，不会被动覆盖）。");
    }
    const extra = data.extra || [];
    if (extra.length) lines.push("本地多出来的 " + extra.length + " 个文件：" + extra.slice(0, 6).join("、"));
    dataUI.text.textContent = lines.join("\n");
  }

  async function loadData(fresh) {
    if (!dataUI.text || S.authDead) return;
    dataUI.badge.textContent = "检查中";
    dataUI.badge.className = "state-pill is-idle";
    if (fresh && dataUI.text) dataUI.text.textContent = "正在向上游（GitHub）查有没有新数据，可能要几秒…";
    try {
      const data = await api("/api/data" + (fresh ? "?fresh=1" : ""));
      dataPaint(data);
    } catch (err) {
      if (!S.authDead) {
        dataUI.badge.textContent = "查不到";
        dataUI.badge.className = "state-pill is-warn";
        dataUI.text.textContent = "检查失败：" + (err.message || err);
      }
    }
  }

  async function dataOp(op, btn) {
    if (btn) btn.disabled = true;
    if (dataUI.text) dataUI.text.textContent = op === "derived" ? "正在重建数据快照…" : "正在拉数据（备份 → 覆盖 → 校验）…";
    try {
      const data = await api("/api/data", { body: { op: op } });
      if (data.data) dataPaint(data.data);
      toast(data.msg || "已执行", data.ok ? "ok" : "error");
      return data;
    } catch (err) {
      toast(err.message || "数据操作失败", "error");
      return null;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function initData() {
    dataUI.text = $("#data-text");
    dataUI.badge = $("#data-badge");
    if (!dataUI.text) return;
    const check = $("#data-check");
    if (check) check.addEventListener("click", () => loadData(true));
    const apply = $("#data-apply");
    if (apply) {
      apply.addEventListener("click", async () => {
        const yes = await openModal("从上游拉取基础数据？会先整份备份，覆盖后校验，校验不过自动回滚。");
        if (yes) dataOp("apply", apply);
      });
    }
    const derived = $("#data-derived");
    if (derived) {
      derived.addEventListener("click", async () => {
        const yes = await openModal("重建数据快照？下次开跑会按模拟程序的库重新生成。");
        if (yes) dataOp("derived", derived);
      });
    }
  }

})();
// ==== 完 ====
