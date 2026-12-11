/* 加密文件传输 · 界面逻辑
   浏览器直接打开 = 原型演示；pywebview 环境 = 真实应用。 */
(() => {
  "use strict";

  const TYPE_LABEL = {
    folder: "文件夹", java: "Java 源文件", xml: "XML 文件", gradle: "Gradle 文件",
    png: "PNG 图像", docx: "Word 文档", pdf: "PDF 文档", zip: "压缩包",
    md: "Markdown", apk: "安装包", file: "文件"
  };

  const DEMO = {
    enc: {
      key: "enc", name: "DESKTOP-2824JBI", encrypted: true,
      path: "D:\\work\\cdg\\common", free: "D: 142 GB 可用",
      rows: [
        { name: "assets", type: "folder", date: "2026-12-09 16:42" },
        { name: "common", type: "folder", date: "2026-12-09 16:31" },
        { name: "Config.java", type: "java", size: 12698, date: "2026-12-09 17:02" },
        { name: "Constant.java", type: "java", size: 10035, date: "2026-12-09 17:01" },
        { name: "MainActivity.java", type: "java", size: 18432, date: "2026-12-09 16:58" },
        { name: "AndroidManifest.xml", type: "xml", size: 3277, date: "2026-12-09 16:55" },
        { name: "strings.xml", type: "xml", size: 1126, date: "2026-12-09 16:54" },
        { name: "gradle.properties", type: "gradle", size: 812, date: "2026-12-09 16:50" },
        { name: "ic_launcher.png", type: "png", size: 43008, date: "2026-12-09 16:48" },
        { name: "release-notes.docx", type: "docx", size: 122880, date: "2026-12-09 16:40", configured: false }
      ]
    },
    clean: {
      key: "clean", name: "CORGET", encrypted: false,
      path: "C:\\Users\\corget\\Desktop", free: "C: 218 GB 可用",
      rows: [
        { name: "Projects", type: "folder", date: "2026-12-09 15:20" },
        { name: "Downloads", type: "folder", date: "2026-12-09 14:08" },
        { name: "transfer", type: "folder", date: "2026-12-09 12:44" },
        { name: "build.gradle", type: "gradle", size: 2140, date: "2026-12-08 22:11" },
        { name: "notes.md", type: "md", size: 8192, date: "2026-12-08 20:35" },
        { name: "screenshot.png", type: "png", size: 1887437, date: "2026-12-08 18:20" },
        { name: "archive.zip", type: "zip", size: 25165824, date: "2026-12-07 11:05" },
        { name: "app-debug.apk", type: "apk", size: 18874368, date: "2026-12-06 09:12" },
        { name: "manual.pdf", type: "pdf", size: 3355443, date: "2026-12-05 17:48", configured: false }
      ]
    }
  };

  const state = {
    runtime: "demo",
    mode: "receiver",
    started: false,
    connected: false,
    connecting: false,
    connectCanceled: false,
    hostname: "CORGET",
    home: "",
    localIp: "",
    port: 51234,
    ips: [],
    peerName: "",
    peerIp: "",
    peerPort: 51234,
    peerHome: "",
    local: { path: null, rows: [], history: [] },
    remote: { path: null, rows: [], history: [] },
    selected: new Set(),
    tasks: new Map(),
    speeds: new Map(),
    refreshed: new Set(),
    config: null,
    pending: new Map(),
    reqSeq: 0,
    approvalId: null,
    transferApprovalId: null,
    peerProto: 1,
    peerHosts: {},
    decryptNotified: new Set(),
    confirmResolve: null,
    accessCode: ""
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const isApp = () => state.runtime === "app";

  function esc(text) {
    return String(text == null ? "" : text).replace(/[&<>"]/g, ch => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]
    ));
  }

  function formatSize(bytes) {
    if (bytes == null) return "—";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    if (bytes < 1024 * 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + " MB";
    return (bytes / 1024 / 1024 / 1024).toFixed(1) + " GB";
  }

  function formatSpeed(bytesPerSecond) {
    if (!bytesPerSecond || bytesPerSecond < 1) return "—";
    if (bytesPerSecond < 1024 * 1024) return (bytesPerSecond / 1024).toFixed(0) + " KB/s";
    return (bytesPerSecond / 1024 / 1024).toFixed(1) + " MB/s";
  }

  function formatDate(timestamp) {
    if (!timestamp) return "—";
    const d = new Date(timestamp * 1000);
    if (Number.isNaN(d.getTime())) return "—";
    const pad = n => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function parentPath(path) {
    if (!path) return null;
    const text = path.replace(/[\\/]+$/, "");
    const index = text.lastIndexOf("\\");
    if (index < 0) return null;
    if (index <= 2) return text.slice(0, 3);
    return text.slice(0, index);
  }

  function call(name, ...args) {
    const api = window.pywebview && window.pywebview.api;
    if (!api || typeof api[name] !== "function") {
      return Promise.reject(new Error("界面桥接未就绪"));
    }
    return api[name](...args);
  }

  function fileIcon(folder) {
    return folder
      ? `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M4 7.5A1.5 1.5 0 0 1 5.5 6h4l2 2h7A1.5 1.5 0 0 1 20 9.5v8A1.5 1.5 0 0 1 18.5 19h-13A1.5 1.5 0 0 1 4 17.5v-10Z"/></svg>`
      : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M6 3.5h7l5 5v12H6v-17Z"/><path d="M13 3.5v5h5"/></svg>`;
  }

  function securityMarkup(encrypted) {
    if (encrypted) {
      return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg>加密主机`;
    }
    return "";
  }

  /* ------------------------------------------------------------ 数据整理 */

  function demoRows(machine) {
    const base = machine.key === "enc" ? "D:\\work\\cdg\\common" : "C:\\Users\\corget\\Desktop";
    return machine.rows.map(row => ({
      ...row,
      id: machine.key + ":" + row.name,
      path: base + "\\" + row.name,
      dir: row.type === "folder",
      date: row.date || "—",
      configured: row.configured !== false
    }));
  }

  function demoPanes() {
    const left = state.mode === "receiver" ? DEMO.clean : DEMO.enc;
    const right = state.mode === "receiver" ? DEMO.enc : DEMO.clean;
    return {
      left: { machine: left, rows: demoRows(left) },
      right: { machine: right, rows: demoRows(right) }
    };
  }

  function paneData(side) {
    if (!isApp()) return demoPanes()[side];
    if (side === "left") {
      return {
        machine: {
          name: state.hostname, encrypted: state.mode === "sender",
          path: state.local.path, free: "", role: "本机"
        },
        rows: state.local.rows
      };
    }
    return {
      machine: {
        name: state.peerName || "未连接", encrypted: state.mode === "receiver",
        path: state.remote.path, free: "", role: "远端"
      },
      rows: state.remote.rows
    };
  }

  function normalizeEntry(entry, side) {
    return {
      ...entry,
      id: side + ":" + entry.path,
      dir: !!entry.dir,
      type: entry.type || (entry.dir ? "folder" : ((entry.ext || "").replace(".", "") || "file")),
      date: entry.date || (entry.mtime ? formatDate(entry.mtime) : "—"),
      configured: entry.configured !== false
    };
  }

  /* ------------------------------------------------------------ 渲染 */

  function pathTextFor(side) {
    if (!isApp()) return paneData(side).machine.path || "";
    if (side === "left") return state.local.path || "此电脑";
    return state.remote.path || (state.connected ? "此电脑" : "未连接");
  }

  function setPathInput(side, text) {
    const el = side === "left" ? $("#leftPathInput") : $("#rightPathInput");
    if (el && document.activeElement !== el) el.value = text;
  }

  function updateStatusLocal() {
    const el = $("#statusLocal");
    if (el) {
      let text = `本机 ${state.hostname || "—"} · ${state.localIp || "—"} · ${state.port || "—"}`;
      if (state.mode === "sender" && state.accessCode) {
        text += ` · 连接码 ${state.accessCode}`;
      }
      el.textContent = text;
    }
  }

  function wirePathInputs() {
    [["left", "leftPathInput"], ["right", "rightPathInput"]].forEach(([side, id]) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener("focus", () => el.select());
      el.addEventListener("keydown", event => {
        if (event.key === "Escape") { el.blur(); return; }
        if (event.key !== "Enter") return;
        event.preventDefault();
        const text = el.value.trim();
        if (!isApp()) { toast("原型只展示一层目录"); el.blur(); return; }
        if (!text) { el.blur(); return; }
        navigate(side, (text === "此电脑" || text === "计算机") ? null : text);
        el.blur();
      });
      el.addEventListener("blur", () => { el.value = pathTextFor(side); });
    });
  }

  function render() {
    const left = paneData("left");
    const right = paneData("right");

    $("#leftTitle").textContent = left.machine.name || "本机";
    $("#rightTitle").textContent = right.machine.name || "远端";
    $("#leftRole").textContent = "本机";
    $("#rightRole").textContent = "远端";
    $("#leftFree").textContent = isApp() ? "" : left.machine.free;
    $("#rightFree").textContent = isApp() ? "" : right.machine.free;

    const leftSecurity = isApp() && !state.started ? "" : securityMarkup(left.machine.encrypted);
    const rightSecurity = isApp() && !state.connected ? "" : securityMarkup(right.machine.encrypted);
    $("#leftSecurity").innerHTML = leftSecurity;
    $("#rightSecurity").innerHTML = rightSecurity;

    setPathInput("left", isApp()
      ? (state.local.path || "此电脑")
      : left.machine.path);
    setPathInput("right", isApp()
      ? (state.remote.path || (state.connected ? "此电脑" : "未连接"))
      : right.machine.path);
    $("#localName").textContent = left.machine.name || "本机";

    const leftEmpty = isApp()
      ? (!state.started ? "选择运行模式后开始" : "当前目录为空")
      : "当前目录为空";
    const rightEmpty = isApp()
      ? (!state.connected ? (state.mode === "sender" ? "等待接收端连接" : "未连接") : "当前目录为空")
      : "当前目录为空";

    $("#leftBody").innerHTML = bodyHTML(left.rows, "left", leftEmpty);
    $("#rightBody").innerHTML = bodyHTML(right.rows, "right", rightEmpty);
    bindRows();
    updateCounts();
    updateDecryptButton();
  }

  function bodyHTML(rows, side, emptyText) {
    if (!rows.length) return `<div class="empty-row">${esc(emptyText)}</div>`;
    return rows.map(row => rowHTML(row, side)).join("");
  }

  function rowHTML(row, side) {
    const checked = state.selected.has(row.id);
    const tag = TYPE_LABEL[row.type] || "文件";
    return `<div class="row${row.dir ? " is-folder" : ""}${checked ? " is-selected" : ""}" data-id="${esc(row.id)}" data-side="${side}" data-path="${esc(row.path)}" data-dir="${row.dir ? "1" : "0"}" role="row">
      <span class="cell-check">
        <label class="check">
          <input type="checkbox" data-id="${esc(row.id)}" ${checked ? "checked" : ""} aria-label="选择 ${esc(row.name)}">
          <span class="box"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m2.5 6.3 2.2 2.2 4.8-5"/></svg></span>
        </label>
      </span>
      <span class="cell-name">
        ${fileIcon(row.dir)}
        <span class="fname">${esc(row.name)}</span>
      </span>
      <span class="cell-date">${esc(row.date || "—")}</span>
      <span class="cell-type">${tag}</span>
      <span class="cell-size">${row.dir ? "—" : formatSize(row.size)}</span>
    </div>`;
  }

  function bindRows() {
    $$(".row").forEach(row => {
      const id = row.dataset.id;
      const input = $("input[type=checkbox]", row);
      input.addEventListener("change", () => {
        if (input.checked) state.selected.add(id);
        else state.selected.delete(id);
        row.classList.toggle("is-selected", input.checked);
        updateCounts();
        updateDecryptButton();
      });
      row.addEventListener("click", event => {
        if (event.target.closest("input, label, button")) return;
        input.checked = !input.checked;
        input.dispatchEvent(new Event("change"));
      });
      row.addEventListener("dblclick", () => {
        if (row.dataset.dir === "1") {
          navigate(row.dataset.side, row.dataset.path);
        }
      });
    });
  }

  function syncSelectAll(id, rows) {
    const el = document.getElementById(id);
    if (!el) return;
    const selected = rows.filter(row => state.selected.has(row.id)).length;
    el.disabled = rows.length === 0;
    el.checked = selected > 0 && selected === rows.length;
    el.indeterminate = selected > 0 && selected < rows.length;
  }

  function updateCounts() {
    const left = paneData("left");
    const right = paneData("right");
    const localSelected = left.rows.filter(row => state.selected.has(row.id)).length;
    const remoteSelected = right.rows.filter(row => state.selected.has(row.id)).length;

    $("#leftCount").textContent = left.rows.length;
    $("#rightCount").textContent = right.rows.length;
    $("#leftSelected").textContent = localSelected;
    $("#rightSelected").textContent = remoteSelected;
    syncSelectAll("selectAllLeft", left.rows);
    syncSelectAll("selectAllRight", right.rows);

    const connectedOk = !isApp() || state.connected;
    const btnSend = $("#btnSend");
    const btnPull = $("#btnPull");
    btnSend.disabled = !(localSelected > 0 && right.machine.path && connectedOk);
    btnPull.disabled = !(remoteSelected > 0 && left.machine.path && connectedOk);
    btnSend.title = "发送本机文件到远端";
    btnPull.title = "拉取远端文件到本机";
    const activeCount = localSelected + remoteSelected;
    $("#railNode").classList.toggle("active", activeCount > 0);

    const hint = $("#railHint");
    if (activeCount > 0) hint.innerHTML = `本机 ${localSelected}<br>远端 ${remoteSelected}`;
    else if (!connectedOk) hint.textContent = "未连接";
    else hint.textContent = "勾选文件";

    const encryptedSide = state.mode === "receiver" ? "right" : "left";
    const selectedUnknown = paneData(encryptedSide).rows.filter(row => selected(row) && row.configured === false).length;
    const banner = $("#queueBanner");
    if (selectedUnknown > 0) {
      banner.hidden = false;
      $("#queueBannerText").textContent = `已选项目中有 ${selectedUnknown} 个未知类型，将按原样传输，可能得到密文。`;
    } else {
      banner.hidden = true;
    }
  }

  function selected(row) {
    return state.selected.has(row.id);
  }

  /* ------------------------------------------------------------ 导航 */

  function navigate(side, path, remember = true) {
    if (!isApp()) {
      toast("原型只展示一层目录");
      return Promise.resolve(false);
    }
    const pane = side === "left" ? state.local : state.remote;
    if (remember && path !== pane.path) pane.history.push(pane.path);
    if (side === "left") {
      return path === null ? loadLocalRoots() : loadLocal(path);
    }
    return path === null ? loadRemoteRoots() : loadRemote(path);
  }

  async function loadLocal(path) {
    try {
      const result = await call("list_local", path);
      if (!result.ok) { toast(result.error || "打开目录失败"); return false; }
      state.local.path = result.path;
      state.local.rows = (result.entries || []).map(entry => normalizeEntry(entry, "left"));
      render();
      return true;
    } catch (exc) {
      toast(exc.message || String(exc));
      return false;
    }
  }

  async function loadLocalRoots() {
    try {
      const result = await call("roots_local");
      if (!result.ok) { toast(result.error || "读取磁盘失败"); return false; }
      state.local.path = null;
      state.local.rows = (result.roots || []).map(item => ({
        name: item.label, dir: true, path: item.path, type: "folder",
        date: "—", configured: true, id: "left:" + item.path
      }));
      render();
      return true;
    } catch (exc) {
      toast(exc.message || String(exc));
      return false;
    }
  }

  async function loadRemote(path) {
    try {
      const result = await remoteRequest("list", path);
      state.remote.path = result.path;
      state.remote.rows = (result.entries || []).map(entry => normalizeEntry(entry, "right"));
      render();
      return true;
    } catch (exc) {
      toast(exc.message || String(exc));
      return false;
    }
  }

  async function loadRemoteRoots() {
    try {
      const result = await remoteRequest("roots");
      state.remote.path = null;
      state.remote.rows = (result.roots || []).map(item => ({
        name: item.label, dir: true, path: item.path, type: "folder",
        date: "—", configured: true, id: "right:" + item.path
      }));
      render();
      return true;
    } catch (exc) {
      toast(exc.message || String(exc));
      return false;
    }
  }

  function remoteRequest(kind, path) {
    const reqId = "r" + (++state.reqSeq);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        state.pending.delete(reqId);
        reject(new Error("请求超时"));
      }, 15000);
      state.pending.set(reqId, { resolve, reject, timer });
      const method = kind === "roots" ? "roots_remote" : "list_remote";
      const args = kind === "roots" ? [reqId] : [reqId, path || ""];
      call(method, ...args).then(result => {
        if (result && result.ok === false) {
          clearTimeout(timer);
          state.pending.delete(reqId);
          reject(new Error(result.error || "请求失败"));
        }
      }).catch(exc => {
        clearTimeout(timer);
        state.pending.delete(reqId);
        reject(exc);
      });
    });
  }

  function settle(reqId, error, value) {
    const pending = state.pending.get(reqId);
    if (!pending) return;
    clearTimeout(pending.timer);
    state.pending.delete(reqId);
    if (error) pending.reject(new Error(error));
    else pending.resolve(value);
  }

  function back(side) {
    const pane = side === "left" ? state.local : state.remote;
    if (!pane.history.length) return;
    const path = pane.history.pop();
    navigate(side, path, false);
  }

  function up(side) {
    const pane = side === "left" ? state.local : state.remote;
    if (!isApp()) { toast("原型只展示一层目录"); return; }
    navigate(side, parentPath(pane.path));
  }

  function refresh(side) {
    const pane = side === "left" ? state.local : state.remote;
    if (!isApp()) { toast("原型只展示一层目录"); return; }
    navigate(side, pane.path, false);
  }

  /* ------------------------------------------------------------ 队列 */

  function jState(task) {
    const map = {
      "等待": "wait", "传输中": "active", "已暂停": "paused",
      "已完成": "done", "部分失败": "error", "失败": "error",
      "已取消": "canceled", "取消中": "active"
    };
    return map[task.state] || "wait";
  }

  function stateDot(jstate) {
    const map = {
      active: '<i class="sdot accent"></i>进行中',
      wait: '<i class="sdot"></i>等待中',
      done: '<i class="sdot ok"></i>已完成',
      paused: '<i class="sdot warn"></i>已暂停',
      error: '<i class="sdot err"></i>失败',
      canceled: '<i class="sdot"></i>已取消'
    };
    return map[jstate] || map.wait;
  }

  function taskPath(task) {
    if (task.direction === "decrypt") return task.phase || "";
    const raw = task.direction === "send" ? task.src : task.dst;
    if (!raw) return "";
    return String(raw).split(";")[0];
  }

  function taskSpeed(task) {
    const entry = state.speeds.get(task.xid);
    return entry ? entry.speed : 0;
  }

  function updateSpeed(task) {
    const now = Date.now();
    const previous = state.speeds.get(task.xid);
    if (!previous) {
      state.speeds.set(task.xid, { done: task.done || 0, time: now, speed: 0 });
      return;
    }
    const seconds = (now - previous.time) / 1000;
    if (seconds > 0.2 && task.done >= previous.done) {
      const speed = (task.done - previous.done) / seconds;
      state.speeds.set(task.xid, { done: task.done, time: now, speed });
    }
  }

  function renderQueue() {
    const tasks = Array.from(state.tasks.values()).reverse();
    const body = $("#queueBody");
    if (!tasks.length) {
      body.innerHTML = '<div class="empty-row">暂无传输任务</div>';
    } else {
      body.innerHTML = tasks.map((task, index) => queueRowHTML(task, index)).join("");
    }
    const counts = { active: 0, wait: 0, paused: 0, done: 0 };
    tasks.forEach(task => {
      const js = jState(task);
      if (counts[js] != null) counts[js] += 1;
    });
    const parts = [];
    if (counts.active) parts.push(`${counts.active} 进行中`);
    if (counts.wait) parts.push(`${counts.wait} 等待`);
    if (counts.paused) parts.push(`${counts.paused} 已暂停`);
    if (counts.done) parts.push(`${counts.done} 已完成`);
    $("#queueCounts").textContent = parts.join(" · ") || "空闲";

    updateDecryptButton();
    $$(".q-row").forEach(row => {
      const xid = row.dataset.id;
      row.querySelectorAll("[data-qact]").forEach(btn => {
        btn.addEventListener("click", event => {
          event.stopPropagation();
          handleTaskAction(xid, btn.dataset.qact);
        });
      });
    });
  }

  function queueRowHTML(task, index) {
    const js = jState(task);
    const total = Number(task.total) || 0;
    const done = Number(task.done) || 0;
    const percent = total > 0 ? Math.min(100, Math.round(done * 100 / total)) : (js === "done" ? 100 : 0);
    const direction = task.direction === "send" ? "→ 发送"
      : task.direction === "decrypt" ? "⇄ 解密" : "← 接收";
    const finished = ["done", "canceled", "error"].includes(js);
    const detail = [
      task.error,
      task.copied ? `原样复制 ${task.copied} 个文件` : "",
      ...(task.skipped || []).map(item => `注意 ${item.rel}（${item.reason || "未解密"}）`),
      ...(task.failed || []).map(item => `失败 ${item.rel}`)
    ].filter(Boolean).join("；");
    return `<div class="q-row${js === "active" ? " is-active" : ""}" data-state="${js}" data-id="${esc(task.xid)}">
      <span class="q-seq">${String(index + 1).padStart(2, "0")}</span>
      <div class="q-file">
        ${fileIcon(false)}
        <div class="q-file-text">
          <div class="q-name" title="${esc(detail || task.title || "")}">${esc(task.title || "传输任务")}</div>
          <div class="q-path">${esc(task.phase || taskPath(task))}</div>
        </div>
      </div>
      <span class="q-dir">${direction}</span>
      <div class="q-progress">
        <div class="bar"><i style="--p:${percent / 100}"></i></div>
        <span class="q-pct">${percent}%</span>
      </div>
      <span class="q-speed">${js === "active" ? formatSpeed(taskSpeed(task)) : "—"}</span>
      <span class="q-size">${formatSize(total)}</span>
      <span class="q-state" title="${esc(task.error || "")}">${stateDot(js)}</span>
      <div class="q-actions">
        ${finished ? "" : `<button data-qact="toggle" title="暂停 / 继续">
          <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M3.5 2.5v7M8.5 2.5v7"/></svg>
        </button>
        <button data-qact="cancel" title="取消">
          <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="m3 3 6 6M9 3l-6 6"/></svg>
        </button>`}
      </div>
    </div>`;
  }

  function handleTaskAction(xid, action) {
    const task = state.tasks.get(xid);
    if (!task) return;
    if (isApp()) {
      if (action === "cancel") call("cancel", xid).catch(() => {});
      else if (task.state === "已暂停") call("resume", xid).catch(() => {});
      else call("pause", xid).catch(() => {});
      return;
    }
    if (action === "cancel") { task.state = "已取消"; task.done = task.done; }
    else if (task.state === "已暂停") task.state = "传输中";
    else if (task.state === "传输中" || task.state === "等待") task.state = "已暂停";
    renderQueue();
  }

  function queueCommand(action) {
    const tasks = Array.from(state.tasks.values());
    if (isApp()) {
      tasks.forEach(task => {
        if (action === "pause" && ["传输中", "等待"].includes(task.state)) call("pause", task.xid).catch(() => {});
        if (action === "resume" && task.state === "已暂停") call("resume", task.xid).catch(() => {});
        if (action === "cancel" && ["传输中", "等待", "已暂停", "取消中"].includes(task.state)) call("cancel", task.xid).catch(() => {});
      });
      if (action === "clear") call("clear_finished").catch(() => {});
    } else {
      if (action === "pause") tasks.forEach(task => { if (["传输中", "等待"].includes(task.state)) task.state = "已暂停"; });
      if (action === "resume") tasks.forEach(task => { if (task.state === "已暂停") task.state = "传输中"; });
      if (action === "cancel") tasks.forEach(task => { if (["传输中", "等待", "已暂停"].includes(task.state)) task.state = "已取消"; });
      if (action === "clear") {
        tasks.forEach(task => { if (["已完成", "已取消"].includes(task.state)) state.tasks.delete(task.xid); });
      }
      renderQueue();
    }
    toast({ pause: "已暂停进行中的任务", resume: "已恢复暂停任务", cancel: "已取消未完成任务", clear: "已清除完成的任务" }[action]);
  }

  /* ------------------------------------------------------------ 传输 */

  function selectedRows(side) {
    return paneData(side).rows.filter(row => state.selected.has(row.id));
  }

  async function startTransfer(kind) {
    const rows = kind === "push" ? selectedRows("left") : selectedRows("right");
    if (!rows.length) {
      toast(kind === "push" ? "请先勾选本机文件" : "请先勾选远端文件");
      return;
    }
    const destination = kind === "push"
      ? paneData("right").machine.path
      : paneData("left").machine.path;
    if (!destination) {
      toast("请先进入目标目录");
      return;
    }
    const ok = await askConfirm(
      kind === "pull" ? "确认拉取" : "确认发送",
      `将 ${rows.length} 个项目传输到：\n${destination}`,
      kind === "pull" ? "开始拉取" : "开始发送"
    );
    if (!ok) return;
    const paths = rows.map(row => row.path);
    if (isApp()) {
      const result = kind === "pull"
        ? await call("fetch", paths, destination)
        : await call("push", paths, destination);
      if (!result.ok) toast(result.error || "加入队列失败");
      return;
    }
    addDemoTask(kind, rows, destination);
  }

  function addDemoTask(kind, rows, destination) {
    const xid = "demo-" + Date.now();
    const total = rows.reduce((sum, row) => sum + (row.size || 0), 0);
    const task = {
      xid,
      direction: kind === "pull" ? "recv" : "send",
      title: rows.length === 1 ? rows[0].name : `${rows[0].name} 等 ${rows.length} 项`,
      src: kind === "push" ? rows.map(row => row.path).join(";") : "",
      dst: kind === "pull" ? destination : destination,
      total,
      done: 0,
      state: "传输中",
      error: ""
    };
    state.tasks.set(xid, task);
    state.speeds.set(xid, { done: 0, time: Date.now(), speed: 0 });
    renderQueue();
    toast(`已加入${kind === "pull" ? "拉取" : "发送"}队列`);
    const timer = setInterval(() => {
      const current = state.tasks.get(xid);
      if (!current || current.state !== "传输中") { clearInterval(timer); return; }
      current.done = Math.min(current.total, current.done + Math.max(4096, Math.round(current.total / 8)));
      updateSpeed(current);
      if (current.done >= current.total) {
        current.state = "已完成";
        clearInterval(timer);
      }
      renderQueue();
    }, 560);
  }

  function askConfirm(title, text, okLabel) {
    $("#confirmTitle").textContent = title;
    $("#confirmText").textContent = text;
    $("#confirmOk").textContent = okLabel || "确认";
    openModal("confirmModal");
    return new Promise(resolve => {
      state.confirmResolve = resolve;
    });
  }

  function resolveConfirm(value) {
    closeModal("confirmModal");
    if (state.confirmResolve) {
      state.confirmResolve(value);
      state.confirmResolve = null;
    }
  }

  /* ------------------------------------------------------------ 事件 */

  function onPyEvent(event) {
    switch (event.type) {
      case "remote_roots":
        settle(event.reqId, event.error, { roots: event.roots || [] });
        return;
      case "remote_list":
        settle(event.reqId, event.error, { path: event.path, entries: event.entries || [] });
        return;
      case "task_add":
      case "task_update": {
        const task = event.task;
        if (!task) return;
        updateSpeed(task);
        state.tasks.set(task.xid, task);
        if (["已完成", "失败", "部分失败"].includes(task.state) && !state.refreshed.has(task.xid)) {
          state.refreshed.add(task.xid);
          if (task.direction === "recv" && state.local.path) loadLocal(state.local.path);
          if (task.direction === "send" && state.connected && state.remote.path) loadRemote(state.remote.path);
          if (task.direction === "decrypt" && state.local.path) loadLocal(state.local.path);
        }
        if (task.direction === "decrypt" && ["已完成", "部分失败", "失败"].includes(task.state)
            && !state.decryptNotified.has(task.xid)) {
          state.decryptNotified.add(task.xid);
          const parts = [task.state];
          if (task.copied) parts.push(`原样复制 ${task.copied} 个`);
          if (task.skipped && task.skipped.length) parts.push(`注意 ${task.skipped.length} 个`);
          if (task.failed && task.failed.length) parts.push(`失败 ${task.failed.length} 个`);
          toast(parts.join(" · "));
        }
        renderQueue();
        return;
      }
      case "task_remove":
        state.tasks.delete(event.xid);
        renderQueue();
        return;
      case "connected":
        onConnected(event);
        return;
      case "disconnected":
        onDisconnected();
        return;
      case "connect_error":
        state.connecting = false;
        setConnectBusy(false);
        if (state.connectCanceled) {
          state.connectCanceled = false;
          setConn("off");
          return;
        }
        setConn("off");
        toast(event.error || "连接失败");
        return;
      case "approval":
        state.approvalId = event.id;
        $("#approvalIp").textContent = event.ip || "";
        $("#approvalDevice").textContent = event.device || event.ip || "";
        openModal("approvalModal");
        return;
      case "approval_cancelled":
        if (state.approvalId === event.id) {
          state.approvalId = null;
          closeModal("approvalModal");
          toast(event.reason === "timeout" ? "连接请求已超时" : "对方已取消连接");
        }
        return;
      case "transfer_approval":
        state.transferApprovalId = event.id;
        $("#taPeer").textContent = event.peer || "接收端";
        $("#taDst").textContent = event.dst || "";
        $("#taCount").textContent = `${event.count || 0} 个文件`;
        $("#taSize").textContent = formatSize(event.total || 0);
        openModal("transferApprovalModal");
        return;
      case "notice":
        toast(event.text || "");
        return;
      default:
        return;
    }
  }

  async function onConnected(event) {
    if (state.connectCanceled) {
      state.connectCanceled = false;
      state.connecting = false;
      setConnectBusy(false);
      try { await call("disconnect"); } catch (exc) { /* ignore */ }
      setConn("off");
      render();
      return;
    }
    state.connected = true;
    state.connecting = false;
    setConnectBusy(false);
    state.peerName = event.name || "";
    state.peerIp = event.ip || "";
    state.peerHome = event.home || "";
    state.peerProto = Number(event.proto || 1);
    state.peerHosts = event.decrypt_hosts || {};
    applyConfigMode();
    state.remote = { path: null, rows: [], history: [] };
    setConn("connected");
    closeModal("connectModal");
    toast(`已连接 ${state.peerName || state.peerIp}`);
    loadRemote(state.peerHome || null);
  }

  function onDisconnected() {
    state.connected = false;
    state.connecting = false;
    state.connectCanceled = false;
    setConnectBusy(false);
    state.peerName = "";
    state.peerIp = "";
    state.peerHome = "";
    state.peerProto = 1;
    state.peerHosts = {};
    applyConfigMode();
    state.remote = { path: null, rows: [], history: [] };
    state.selected.clear();
    setConn(state.started ? (state.mode === "sender" ? "waiting" : "off") : "off");
    render();
  }

  /* ------------------------------------------------------------ 启动 / 连接 */

  function randomCode() {
    return String(Math.floor(Math.random() * 1000000)).padStart(6, "0");
  }

  async function startMode(mode) {
    if (!isApp()) return;
    try {
      const result = await call("start_mode", mode);
      if (!result.ok) {
        toast(result.error || "启动失败");
        return;
      }
      state.mode = mode;
      state.started = true;
      state.accessCode = result.code || "";
      $("#connCodeBtn").hidden = mode !== "sender";
      state.hostname = result.hostname || "本机";
      state.home = result.home || "";
      state.port = result.port || state.port;
      state.ips = result.ips || [];
      state.localIp = state.ips[0] || "";
      updateStatusLocal();
      $$("[data-mode-btn]").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.modeBtn === mode);
        btn.disabled = true;
      });
      closeModal("startModal");
      applyConfigMode();
      if (mode === "receiver") {
        setConn("off");
        openConnectModal();
      } else {
        setConn("waiting");
      }
      await loadLocal(state.home || null);
      render();
    } catch (exc) {
      toast(exc.message || String(exc));
    }
  }

  function setConn(mode) {
    const pill = $("#connPill");
    const text = $("#connText");
    const endpoint = $("#connEp");
    const disconnect = $("#connDisconnect");
    if (disconnect) disconnect.disabled = !state.connected;
    if (mode === "connected") {
      pill.dataset.state = "on";
      text.textContent = "已连接";
      endpoint.style.display = "";
      endpoint.textContent = `${state.peerIp}:${state.peerPort}`;
    } else if (mode === "waiting") {
      pill.dataset.state = "off";
      text.textContent = "等待连接";
      endpoint.style.display = "";
      endpoint.textContent = `端口 ${state.port} · ${state.localIp || state.ips[0] || ""}`;
    } else if (mode === "busy") {
      pill.dataset.state = "off";
      text.textContent = "正在连接";
      endpoint.style.display = "none";
    } else {
      pill.dataset.state = "off";
      text.textContent = "未连接";
      endpoint.style.display = "none";
    }
  }

  function openConnectModal() {
    if (state.connecting) return;
    state.connectCanceled = false;
    setConnectBusy(false);
    openModal("connectModal");
  }

  function openCodeModal() {
    if (!isApp()) return;
    const input = $("#codeInput");
    if (input) input.value = state.accessCode || "";
    openModal("codeModal");
  }

  async function saveCode() {
    const input = $("#codeInput");
    const code = input.value.trim();
    if (code && !/^\d{6}$/.test(code)) {
      toast("连接码需为 6 位数字");
      return;
    }
    try {
      const result = await call("set_code", code);
      if (!result.ok) {
        toast(result.error || "保存失败");
        return;
      }
      state.accessCode = result.code || "";
      updateStatusLocal();
      closeModal("codeModal");
      toast(code ? "连接码已更新" : "已清空，下次启动将随机生成");
    } catch (exc) {
      toast(exc.message || String(exc));
    }
  }

  function setConnectBusy(busy) {
    const host = $("#connHost");
    const port = $("#connPort");
    const code = $("#connCode");
    const btn = $("#doConnect");
    const cancel = $("#connectCancel");
    const status = $("#connectStatus");
    if (!host || !port || !btn || !cancel || !status) return;
    host.disabled = busy;
    port.disabled = busy;
    if (code) code.disabled = busy;
    btn.disabled = busy;
    btn.textContent = busy ? "连接中…" : "连接";
    cancel.textContent = busy ? "取消连接" : "取消";
    status.hidden = !busy;
  }

  async function cancelConnect() {
    if (state.connecting) {
      state.connectCanceled = true;
      state.connecting = false;
      try { await call("cancel_connect"); } catch (exc) { /* ignore */ }
    }
    setConnectBusy(false);
    closeModal("connectModal");
    setConn("off");
  }

  async function doConnect() {
    if (state.connecting) return;
    const ip = $("#connHost").value.trim();
    const port = Number($("#connPort").value.trim() || state.port);
    const code = $("#connCode") ? $("#connCode").value.trim() : "";
    if (!ip) { toast("请输入发送端 IP"); return; }
    if (code && !/^\d{6}$/.test(code)) { toast("连接码需为 6 位数字"); return; }
    if (!isApp()) {
      state.connected = true;
      state.peerIp = ip;
      state.peerPort = port;
      setConn("connected");
      closeModal("connectModal");
      toast(`已连接 ${ip}`);
      return;
    }
    state.peerPort = port;
    state.connectCanceled = false;
    state.connecting = true;
    setConnectBusy(true);
    setConn("busy");
    try {
      const result = await call("connect", ip, port, code);
      if (!result.ok) {
        state.connecting = false;
        setConnectBusy(false);
        setConn("off");
        toast(result.error || "连接失败");
      }
    } catch (exc) {
      state.connecting = false;
      setConnectBusy(false);
      setConn("off");
      toast(exc.message || String(exc));
    }
  }

  async function answerTransferApproval(allow) {
    const aid = state.transferApprovalId;
    state.transferApprovalId = null;
    closeModal("transferApprovalModal");
    if (isApp() && aid) {
      try {
        const result = await call("answer_transfer_approval", aid, allow);
        if (!result.ok) {
          toast(result.error || "审批已失效");
          return;
        }
      } catch (exc) {
        toast(exc.message || String(exc));
        return;
      }
    }
    toast(allow ? "已允许写入" : "已拒绝写入");
  }

  function decryptBusy() {
    return Array.from(state.tasks.values()).some(
      task => task.direction === "decrypt" && !["已完成", "失败", "部分失败", "已取消"].includes(task.state)
    );
  }

  function updateDecryptButton() {
    const btn = $("#btnDecrypt");
    if (!btn) return;
    const rows = selectedRows("left");
    const ready = isApp() && state.mode === "receiver" && state.connected
      && state.peerProto >= 2 && !decryptBusy() && rows.length > 0;
    btn.disabled = !ready;
    btn.title = !isApp() ? "原型不执行真实解密"
      : state.mode !== "receiver" ? "仅接收端可发起解密"
      : !state.connected ? "未连接发送端"
      : state.peerProto < 2 ? "发送端版本过旧，请升级"
      : decryptBusy() ? "已有解密作业进行中"
      : !rows.length ? "请先勾选本机文件或文件夹"
      : "将本机加密文件送到发送端解密";
  }

  async function startDecrypt() {
    const rows = selectedRows("left");
    if (!rows.length) { toast("请先勾选本机文件或文件夹"); return; }
    const destination = state.local.path || "";
    const ok = await askConfirm(
      "确认解密",
      `将 ${rows.length} 个项目送到发送端解密，明文会保存到本机同级目录：\n${destination}`,
      "开始解密"
    );
    if (!ok) return;
    if (!isApp()) { toast("原型不执行真实解密"); return; }
    const result = await call("decrypt_local", rows.map(row => row.path));
    if (!result.ok) toast(result.error || "发起解密失败");
    updateDecryptButton();
  }

  async function answerApproval(allow) {
    const aid = state.approvalId;
    state.approvalId = null;
    closeModal("approvalModal");
    if (isApp() && aid) {
      try {
        const result = await call("answer_approval", aid, allow);
        if (!result.ok) {
          toast(result.error || "审批已失效");
          return;
        }
      } catch (exc) {
        toast(exc.message || String(exc));
        return;
      }
    }
    toast(allow ? "已允许连接" : "已拒绝连接请求");
  }

  /* ------------------------------------------------------------ 配置 */

  async function loadConfig() {
    if (!isApp()) return;
    try {
      const cfg = await call("get_config");
      if (!cfg || !cfg.ok) return;
      state.config = cfg;
      state.hostname = cfg.hostname || state.hostname;
      state.port = cfg.port || state.port;
      $("#cfgPort").value = cfg.port;
      $("#cfgFallback").value = cfg.unknown_fallback || "Code.exe";
      setRadio("unknown", cfg.unknown_action || "passthrough");
      renderMappings(cfg.hosts || {});
      if (cfg.ips && cfg.ips.length) state.localIp = cfg.ips[0];
      updateStatusLocal();
      $("#startConfigPath").textContent = cfg.config_path || "";
      if (cfg.version) $("#appVersion").textContent = "v" + cfg.version;
      if (cfg.warning) toast(cfg.warning);
      applyConfigMode();
    } catch (exc) {
      /* 配置读取失败时保持默认值 */
    }
  }

  function renderPeerMap(hosts) {
    const list = $("#peerMapList");
    if (!list) return;
    const keys = Object.keys(hosts || {}).sort();
    if (!keys.length) {
      list.innerHTML = '<div class="muted">尚未连接发送端</div>';
      return;
    }
    list.innerHTML = keys.map(ext =>
      `<div class="map-row"><span class="ext">${esc(ext)}</span><span class="host">${esc(hosts[ext] || "—")}</span></div>`
    ).join("");
  }

  /* 接收端不监听、不解密，相关配置只读并向发送端看齐 */
  function applyConfigMode() {
    const asReceiver = state.started && state.mode === "receiver";
    $$("[data-sender-only]").forEach(el => { el.hidden = asReceiver; });
    const peerSection = $("#peerReadSection");
    if (peerSection) peerSection.hidden = !asReceiver;
    renderPeerMap(asReceiver ? state.peerHosts : {});
  }

  function setRadio(name, value) {
    $$(`input[name="${name}"]`).forEach(input => {
      input.checked = input.value === value;
    });
  }

  function getRadio(name) {
    const input = $(`input[name="${name}"]:checked`);
    return input ? input.value : "";
  }

  function addMapRow(ext = "", host = "") {
    const row = document.createElement("div");
    row.className = "map-row";
    row.innerHTML = `<input class="ext ext-in" value="${esc(ext)}" placeholder=".pdf" aria-label="扩展名">
      <input class="host host-in" value="${esc(host)}" placeholder="wps.exe" aria-label="宿主进程">
      <button aria-label="删除">×</button>`;
    $("#mapList").appendChild(row);
    bindMapRemove(row);
    return row;
  }

  function renderMappings(hosts) {
    const list = $("#mapList");
    list.innerHTML = "";
    const keys = Object.keys(hosts).sort();
    if (!keys.length) {
      addMapRow();
    } else {
      keys.forEach(ext => addMapRow(ext, hosts[ext]));
    }
  }

  function bindMapRemove(row) {
    const button = row.querySelector("button");
    if (button) button.addEventListener("click", () => row.remove());
  }

  async function saveConfig() {
    if (!isApp()) {
      closeDrawer();
      toast("原型模式：配置未写入");
      return;
    }
    const hosts = {};
    $$("#mapList .map-row").forEach(row => {
      const extInput = row.querySelector(".ext");
      const hostInput = row.querySelector(".host");
      if (!extInput || !hostInput) return;
      let ext = extInput.value.trim().toLowerCase();
      if (!ext) return;
      if (!ext.startsWith(".")) ext = "." + ext;
      hosts[ext] = hostInput.value.trim();
    });
    const payload = {
      port: Number($("#cfgPort").value.trim() || state.port),
      hosts,
      unknown_action: getRadio("unknown"),
      unknown_fallback: $("#cfgFallback").value.trim()
    };
    const result = await call("save_config", payload);
    toast(result.message || result.error || (result.ok ? "已保存" : "保存失败"));
    if (result.ok) {
      closeDrawer();
      loadConfig();
    }
  }

  /* ------------------------------------------------------------ 抽屉 / 弹窗 */

  function openDrawer() {
    applyConfigMode();
    $("#drawer").classList.add("show");
    $("#drawerScrim").classList.add("show");
    $("#drawer").setAttribute("aria-hidden", "false");
  }

  function closeDrawer() {
    $("#drawer").classList.remove("show");
    $("#drawerScrim").classList.remove("show");
    $("#drawer").setAttribute("aria-hidden", "true");
  }

  function openModal(id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.add("show");
    el.setAttribute("aria-hidden", "false");
  }

  function closeModal(id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.remove("show");
    el.setAttribute("aria-hidden", "true");
  }

  /* ------------------------------------------------------------ 演示模式 */

  function seedDemoTasks() {
    state.tasks.clear();
    const items = [
      { xid: "t1", direction: "recv", title: "Config.java", src: "", dst: "F:\\test\\common\\Config.java", total: 12698, done: 8634, state: "传输中", error: "" },
      { xid: "t2", direction: "recv", title: "Constant.java", src: "", dst: "F:\\test\\common\\Constant.java", total: 10035, done: 0, state: "等待", error: "" },
      { xid: "t3", direction: "recv", title: "build.gradle", src: "", dst: "F:\\test\\common\\build.gradle", total: 2140, done: 2140, state: "已完成", error: "" },
      { xid: "t4", direction: "recv", title: "release-notes.docx", src: "", dst: "F:\\test\\common\\release-notes.docx", total: 122880, done: 41779, state: "已暂停", error: "" },
      { xid: "t5", direction: "decrypt", title: "src 文件夹", src: "", dst: "", total: 200000, done: 66000, state: "传输中", phase: "解密回传", error: "" }
    ];
    items.forEach(item => state.tasks.set(item.xid, item));
  }

  function initDemo() {
    state.runtime = "demo";
    document.documentElement.dataset.runtime = "demo";
    state.mode = "receiver";
    state.connected = true;
    state.peerIp = "192.168.1.23";
    state.peerPort = 51234;
    state.hostname = "CORGET";
    state.port = 51234;
    state.localIp = "192.168.1.10";
    state.selected = new Set(["enc:Config.java", "enc:Constant.java"]);
    state.peerProto = 2;
    seedDemoTasks();
    setConn("connected");
    updateStatusLocal();
    render();
    renderQueue();
  }

  /* ------------------------------------------------------------ 应用模式 */

  function enterAppMode() {
    if (state.runtime === "app") return;
    state.runtime = "app";
    document.documentElement.dataset.runtime = "app";
    if (window.pywebview && window.pywebview.api) {
      call("set_window_theme", document.documentElement.dataset.theme).catch(() => {});
    }
    state.mode = "receiver";
    state.started = false;
    state.connected = false;
    state.connecting = false;
    state.connectCanceled = false;
    setConnectBusy(false);
    state.hostname = "";
    state.localIp = "";
    state.accessCode = "";
    updateStatusLocal();
    state.selected = new Set();
    state.tasks.clear();
    state.speeds.clear();
    state.refreshed.clear();
    state.decryptNotified.clear();
    state.local = { path: null, rows: [], history: [] };
    state.remote = { path: null, rows: [], history: [] };
    $$("[data-mode-btn]").forEach(btn => {
      btn.disabled = true;
      btn.classList.remove("active");
    });
    $("#connHost").value = "";
    $("#connCode").value = "";
    $("#codeInput").value = "";
    $("#connCodeBtn").hidden = true;
    setConn("off");
    render();
    renderQueue();
    openModal("startModal");
    loadConfig();
  }

  /* ------------------------------------------------------------ 窗口 / 主题 / 提示 */

  function toast(message) {
    if (!message) return;
    const el = $("#toast");
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove("show"), 2000);
  }

  /* ------------------------------------------------------------ 列宽拖动 */

  const COL_VARS = ["--col-name", "--col-date", "--col-type", "--col-size"];

  function applyColumnWidths(widths) {
    const sum = widths.reduce((a, b) => a + b, 0) || 1;
    const scale = 100 / sum;
    widths.forEach((width, index) => {
      document.documentElement.style.setProperty(
        COL_VARS[index], `minmax(0, ${(width * scale).toFixed(2)}fr)`
      );
    });
  }

  function startColumnResize(event, index, cells) {
    if (index + 1 >= cells.length) return;
    event.preventDefault();
    event.stopPropagation();
    const widths = cells.map(cell => cell.getBoundingClientRect().width);
    const startX = event.clientX;
    const move = moveEvent => {
      const delta = moveEvent.clientX - startX;
      const next = widths.slice();
      next[index] = Math.max(52, widths[index] + delta);
      next[index + 1] = Math.max(52, widths[index + 1] - delta);
      applyColumnWidths(next);
    };
    const stop = () => {
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", stop);
      document.body.classList.remove("col-resizing");
    };
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", stop);
    document.body.classList.add("col-resizing");
  }

  function enableColumnResize() {
    $$(".thead").forEach(head => {
      const cells = Array.from(head.children).slice(1);
      cells.slice(0, -1).forEach((cell, index) => {
        if (!cell.querySelector(".col-grip")) {
          const grip = document.createElement("span");
          grip.className = "col-grip";
          grip.setAttribute("aria-hidden", "true");
          cell.appendChild(grip);
          grip.addEventListener("mousedown", event => startColumnResize(event, index, cells));
        }
      });
    });
  }

  function wireStaticUI() {
    wirePathInputs();
    enableColumnResize();

    const titlebar = $(".titlebar");
    if (titlebar) {
      titlebar.addEventListener("dblclick", event => {
        if (!isApp()) return;
        if (event.target.closest("button, input, .conn-wrap, .popover")) return;
        call("window_toggle_max").catch(() => {});
      });
      titlebar.addEventListener("pointerdown", event => {
        if (!isApp()) return;
        if (event.button !== 0) return;
        if (event.target.closest("button, input, .conn-wrap, .popover, .win-group")) return;
        call("start_window_drag").catch(() => {});
        const stop = () => {
          document.removeEventListener("pointerup", stop);
          document.removeEventListener("pointercancel", stop);
          call("stop_window_drag").catch(() => {});
        };
        document.addEventListener("pointerup", stop);
        document.addEventListener("pointercancel", stop);
      });
    }

    $$("[data-mode-btn]").forEach(btn => {
      btn.addEventListener("click", () => {
        if (isApp()) return;
        state.mode = btn.dataset.modeBtn;
        $$("[data-mode-btn]").forEach(item => item.classList.toggle("active", item === btn));
        render();
      });
    });

    $$("#selectAllLeft, #selectAllRight").forEach(el => {
      el.addEventListener("change", () => {
        const side = el.id === "selectAllLeft" ? "left" : "right";
        const rows = paneData(side).rows;
        rows.forEach(row => {
          if (el.checked) state.selected.add(row.id);
          else state.selected.delete(row.id);
        });
        render();
      });
    });

    $$(".pane-tools .tbtn").forEach(btn => {
      btn.addEventListener("click", () => {
        const pane = btn.closest(".pane");
        const side = pane && pane.id === "paneLeft" ? "left" : "right";
        const title = btn.getAttribute("title") || "";
        if (!isApp()) { toast("原型只展示一层目录"); return; }
        if (title === "返回") back(side);
        else if (title === "上一级") up(side);
        else refresh(side);
      });
    });

    $$(".pane-tools .drive").forEach(btn => {
      btn.addEventListener("click", () => {
        const pane = btn.closest(".pane");
        const side = pane && pane.id === "paneLeft" ? "left" : "right";
        navigate(side, null);
      });
    });

    $("#settingsBtn").addEventListener("click", openDrawer);
    $("#drawerClose").addEventListener("click", closeDrawer);
    $("#drawerCancel").addEventListener("click", closeDrawer);
    $("#drawerScrim").addEventListener("click", closeDrawer);
    $("#drawerSave").addEventListener("click", saveConfig);
    $("#queueBannerLink").addEventListener("click", openDrawer);
    $("#mapAdd").addEventListener("click", () => addMapRow());

    $$("[data-q]").forEach(btn => {
      btn.addEventListener("click", () => queueCommand(btn.dataset.q));
    });

    $("#btnPull").addEventListener("click", () => startTransfer("pull"));
    $("#btnSend").addEventListener("click", () => startTransfer("push"));

    $("#confirmOk").addEventListener("click", () => resolveConfirm(true));
    $("#confirmCancel").addEventListener("click", () => resolveConfirm(false));

    $("#connPill").addEventListener("click", () => {
      if (state.connected) return;
      if (isApp() && state.mode === "sender") { toast("等待接收端连接"); return; }
      openConnectModal();
    });

    $("#connMore").addEventListener("click", event => {
      event.stopPropagation();
      $("#connMenu").classList.toggle("show");
    });
    document.addEventListener("click", event => {
      if (!event.target.closest(".conn-wrap")) $("#connMenu").classList.remove("show");
    });
    $("#connMenu").addEventListener("click", async event => {
      const act = event.target.closest("button")?.dataset.act;
      if (act !== "disconnect") return;
      $("#connMenu").classList.remove("show");
      if (isApp()) {
        try { await call("disconnect"); } catch (exc) { /* ignore */ }
      } else {
        state.connected = false;
        setConn("off");
        toast("已断开连接");
      }
    });

    $("#doConnect").addEventListener("click", doConnect);
    $("#connectCancel").addEventListener("click", cancelConnect);
    $("#allowConnect").addEventListener("click", () => answerApproval(true));
    $("#denyConnect").addEventListener("click", () => answerApproval(false));
    $("#taAllow").addEventListener("click", () => answerTransferApproval(true));
    $("#taDeny").addEventListener("click", () => answerTransferApproval(false));
    $("#btnDecrypt").addEventListener("click", startDecrypt);

    $$("[data-start]").forEach(btn => {
      btn.addEventListener("click", () => startMode(btn.dataset.start));
    });

    $("#connCodeBtn").addEventListener("click", () => {
      $("#connMenu").classList.remove("show");
      openCodeModal();
    });
    $("#codeRandom").addEventListener("click", () => {
      $("#codeInput").value = randomCode();
    });
    $("#codeSave").addEventListener("click", saveCode);
    $("#codeCancel").addEventListener("click", () => closeModal("codeModal"));

    ["#connCode", "#codeInput"].forEach(sel => {
      $(sel).addEventListener("input", event => {
        event.target.value = event.target.value.replace(/\D/g, "").slice(0, 6);
      });
    });

    $("#previewConnect").addEventListener("click", () => { closeDrawer(); openConnectModal(); });
    $("#previewApproval").addEventListener("click", () => { closeDrawer(); openModal("approvalModal"); });
    $("#previewDisconnected").addEventListener("click", () => {
      closeDrawer();
      if (isApp()) {
        call("disconnect").catch(() => {});
      } else {
        state.connected = false;
        setConn("off");
      }
    });

    $$("[data-win]").forEach(btn => {
      btn.addEventListener("click", () => {
        if (!isApp()) return;
        call("window_" + btn.dataset.win).catch(() => {});
      });
    });

    $("#themeBtn").addEventListener("click", () => {
      const root = document.documentElement;
      const next = root.dataset.theme === "dark" ? "light" : "dark";
      root.dataset.theme = next;
      if (isApp()) call("set_window_theme", next).catch(() => {});
      $("#themeIcon").innerHTML = next === "dark"
        ? '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5Z"/>'
        : '<circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M3 12h2M19 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4"/>';
    });

    document.addEventListener("keydown", event => {
      if (event.key !== "Escape") return;
      closeDrawer();
      $("#connMenu").classList.remove("show");
      // 连接/审批/确认弹窗必须显式选择，不允许按 Esc 关闭
    });
  }

  window.onPyEvent = onPyEvent;
  window.enterAppMode = enterAppMode;
  window.addEventListener("pywebviewready", () => {
    if (state.runtime !== "app") enterAppMode();
  });

  // 兼容 pywebview 注入时机晚于脚本执行的情况
  const bridgePoll = setInterval(() => {
    if (window.pywebview && window.pywebview.api) {
      clearInterval(bridgePoll);
      if (state.runtime !== "app") enterAppMode();
    }
  }, 150);
  setTimeout(() => clearInterval(bridgePoll), 8000);

  wireStaticUI();
  initDemo();
})();
