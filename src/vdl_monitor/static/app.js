(function () {
  "use strict";

  var TOKEN_KEY = "vdl_monitor_token";
  var state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    interval: 2000,
    timer: null,
    selectedNode: null,
    historyPage: 0,
    historyPageSize: 20,
    historyTotalPages: 0,
    refreshing: false,
  };

  var els = {
    connection: document.getElementById("connection-pill"),
    lastUpdated: document.getElementById("last-updated"),
    tokenInput: document.getElementById("token-input"),
    tokenSave: document.getElementById("token-save"),
    tokenClear: document.getElementById("token-clear"),
    autoRefresh: document.getElementById("auto-refresh"),
    refreshNow: document.getElementById("refresh-now"),
    overviewCards: document.getElementById("overview-cards"),
    nodesSummary: document.getElementById("nodes-summary"),
    nodesBody: document.getElementById("nodes-body"),
    nodeTasksTitle: document.getElementById("node-tasks-title"),
    nodeTasksSummary: document.getElementById("node-tasks-summary"),
    nodeTasksBody: document.getElementById("node-tasks-body"),
    queueSummary: document.getElementById("queue-summary"),
    queueChips: document.getElementById("queue-status-chips"),
    streamGrid: document.getElementById("stream-grid"),
    waitingBody: document.getElementById("waiting-body"),
    dlqBody: document.getElementById("dlq-body"),
    historySummary: document.getElementById("history-summary"),
    historyBody: document.getElementById("history-body"),
    historyPrev: document.getElementById("history-prev"),
    historyNext: document.getElementById("history-next"),
    historyPageInfo: document.getElementById("history-page-info"),
    statsGrid: document.getElementById("stats-grid"),
  };

  var STATUS_LABELS = {
    queued: "排队中",
    expanding: "解析中",
    running: "运行中",
    uploading: "上传中",
    completed: "已完成",
    partial: "部分完成",
    failed: "失败",
    canceled: "已取消",
  };

  var PHASE_LABELS = {
    downloading: "下载中",
    merging: "合并中",
    uploading: "上传中",
    expanding: "解析中",
    running: "执行中",
    queued: "排队中",
  };

  var ROLE_LABELS = {
    leader: "Leader",
    follower: "Follower",
    offline: "Offline",
  };

  var STAT_LABELS = {
    tasks_total: "任务总数",
    completed: "已完成",
    failed: "失败",
    canceled: "已取消",
    batches_finished: "批次完成",
  };

  function esc(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatBytes(value) {
    var num = Number(value);
    if (!isFinite(num) || num <= 0) return "0B";
    var units = ["B", "KB", "MB", "GB", "TB"];
    var idx = 0;
    while (num >= 1024 && idx < units.length - 1) {
      num /= 1024;
      idx += 1;
    }
    return num.toFixed(idx === 0 ? 0 : 1) + units[idx];
  }

  function formatSpeed(value) {
    if (value === null || value === undefined || !isFinite(Number(value))) return "-";
    return formatBytes(value) + "/s";
  }

  function formatEta(value) {
    if (value === null || value === undefined || !isFinite(Number(value))) return "-";
    var sec = Math.max(0, Math.floor(Number(value)));
    var m = Math.floor(sec / 60);
    var s = sec % 60;
    return String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
  }

  function formatMs(value) {
    var ms = Number(value);
    if (!isFinite(ms) || ms === -2) return "-";
    if (ms === -1) return "无过期";
    if (ms < 0) return "-";
    if (ms < 1000) return ms + "ms";
    return (ms / 1000).toFixed(1) + "s";
  }

  function formatTime(value) {
    if (value === null || value === undefined || value === "") return "-";
    var num = Number(value);
    if (!isFinite(num) || num <= 0) return String(value);
    var d = new Date(num * 1000);
    if (isNaN(d.getTime())) return String(value);
    return d.toLocaleString("zh-CN", { hour12: false });
  }

  function statusBadge(status) {
    var key = String(status || "unknown");
    var known = ["queued", "expanding", "running", "uploading", "completed", "partial", "failed", "canceled"];
    var cls = known.indexOf(key) >= 0 ? key : "other";
    return '<span class="badge badge-' + cls + '">' + esc(STATUS_LABELS[key] || key) + "</span>";
  }

  function roleBadge(role) {
    var key = String(role || "follower");
    return '<span class="badge badge-' + esc(key) + '">' + esc(ROLE_LABELS[key] || key) + "</span>";
  }

  function phaseLabel(phase) {
    var key = String(phase || "");
    return PHASE_LABELS[key] || key || "-";
  }

  function progressBar(percent) {
    var value = Number(percent);
    if (!isFinite(value)) value = 0;
    value = Math.max(0, Math.min(100, value));
    return (
      '<div class="progress"><span style="width:' + value.toFixed(1) + '%"></span></div>' +
      '<div class="progress-label">' + value.toFixed(1) + "%</div>"
    );
  }

  function titleAndUrl(title, url) {
    var main = title ? esc(title) : esc(url || "-");
    var sub = title && url ? '<div class="sub-line">' + esc(url) + "</div>" : "";
    return '<div class="ellipsis">' + main + "</div>" + sub;
  }

  function setConnection(kind, text) {
    els.connection.className = "pill pill-" + kind;
    els.connection.textContent = text;
  }

  async function api(path) {
    var headers = {};
    if (state.token) headers["X-Monitor-Token"] = state.token;
    var response = await fetch(path, { headers: headers, cache: "no-store" });
    var data = null;
    try {
      data = await response.json();
    } catch (err) {
      data = null;
    }
    if (!response.ok) {
      var message = data && data.detail ? data.detail : "HTTP " + response.status;
      var error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function renderOverview(data) {
    var counts = data.status_counts || {};
    var leader = data.leader || {};
    var leaderText = leader.node_id || "无";
    var leaderSub = leader.node_id
      ? (leader.alive ? "在线" : "无活跃心跳")
      : "当前没有 Leader 租约";
    var cards = [
      { label: "当前 Leader", value: leaderText, sub: leaderSub, small: true },
      { label: "任期", value: String(data.leader && data.leader.term !== undefined ? data.leader.term : 0), sub: "fencing term" },
      { label: "Leader 租约剩余", value: formatMs(leader.lease_ttl_ms), sub: "vdl:leader PTTL" },
      {
        label: "节点在线",
        value: String(data.nodes_online) + " / " + String(data.nodes_total),
        sub: "离线 " + String(data.nodes_offline),
      },
      {
        label: "活跃任务",
        value: String(data.active_tasks),
        sub: "运行 " + String(counts.running || 0) + " · 上传 " + String(counts.uploading || 0),
      },
      {
        label: "排队 / 解析中",
        value: String((counts.queued || 0) + (counts.expanding || 0)),
        sub: "排队 " + String(counts.queued || 0) + " · 解析 " + String(counts.expanding || 0),
      },
      { label: "死信", value: String(data.dlq_length), sub: "vdl:tasks:dlq" },
      { label: "历史记录", value: String(data.history_total), sub: "最近 30 天" },
    ];
    els.overviewCards.innerHTML = cards
      .map(function (card) {
        return (
          '<div class="card">' +
          '<div class="card-label">' + esc(card.label) + "</div>" +
          '<div class="card-value' + (card.small ? " small" : "") + '">' + esc(card.value) + "</div>" +
          '<div class="card-sub">' + esc(card.sub || "") + "</div>" +
          "</div>"
        );
      })
      .join("");
  }

  function renderNodes(data) {
    var nodes = data.nodes || [];
    var online = nodes.filter(function (n) { return n.alive; }).length;
    els.nodesSummary.textContent =
      "在线 " + online + " / 共 " + nodes.length + " · Leader " + (data.leader_node_id || "无");
    if (!nodes.length) {
      els.nodesBody.innerHTML = '<tr><td colspan="7" class="empty">暂无节点注册</td></tr>';
      return;
    }
    els.nodesBody.innerHTML = nodes
      .map(function (node) {
        var selected = state.selectedNode === node.node_id;
        var util = Math.max(0, Math.min(100, Number(node.utilization || 0) * 100));
        return (
          '<tr class="clickable' + (node.alive ? "" : " offline") + (selected ? " selected" : "") +
          '" data-node-id="' + esc(node.node_id) + '">' +
          "<td><span class=\"mono\">" + esc(node.node_id) + "</span>" +
          (node.hostname ? '<div class="sub-line">' + esc(node.hostname) + "</div>" : "") + "</td>" +
          "<td>" + roleBadge(node.role) + "</td>" +
          "<td>" + esc(formatMs(node.heartbeat_ttl_ms)) + "</td>" +
          "<td>" + esc(node.current_tasks) + " / " + esc(node.concurrency) + "</td>" +
          "<td>" + progressBar(util) + "</td>" +
          "<td>" + esc(node.version || "-") + "</td>" +
          "<td>" + esc(formatTime(node.started_at)) + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderNodeTasksEmpty(message) {
    els.nodeTasksTitle.textContent = "节点任务执行";
    els.nodeTasksSummary.textContent = "";
    els.nodeTasksBody.innerHTML =
      '<tr><td colspan="9" class="empty">' + esc(message || "点击上方节点查看执行中的任务") + "</td></tr>";
  }

  function renderNodeTasks(data) {
    var node = data.node || {};
    var tasks = data.tasks || [];
    els.nodeTasksTitle.textContent = "节点任务执行 · " + (node.node_id || "");
    els.nodeTasksSummary.textContent =
      "当前 " + tasks.length + " 个任务 · 角色 " + (ROLE_LABELS[node.role] || node.role || "-") +
      " · 并发 " + (node.current_tasks || 0) + "/" + (node.concurrency || 0);
    if (!tasks.length) {
      els.nodeTasksBody.innerHTML =
        '<tr><td colspan="9" class="empty">该节点当前没有持有租约的执行中任务</td></tr>';
      return;
    }
    els.nodeTasksBody.innerHTML = tasks
      .map(function (task) {
        var kindText = task.kind === "batch"
          ? "批次" + (task.total_items ? " " + task.index + "/" + task.total_items : "")
          : "条目" + (task.index ? " #" + task.index : "");
        var etaText = task.phase === "uploading" ? "-" : formatEta(task.eta);
        var speedText = task.phase === "uploading" ? "-" : formatSpeed(task.speed);
        return (
          "<tr>" +
          '<td><span class="mono">' + esc(task.id) + '</span><div class="sub-line">' + esc(kindText) + "</div></td>" +
          "<td>" + titleAndUrl(task.title, task.url) + "</td>" +
          "<td>" + statusBadge(task.status) + "</td>" +
          "<td>" + esc(phaseLabel(task.phase)) + "</td>" +
          "<td>" + progressBar(task.percent) + "</td>" +
          "<td>" + esc(speedText) + "<div class=\"sub-line\">ETA " + esc(etaText) + "</div></td>" +
          "<td>" + esc(task.attempts) + " / " + esc(task.max_attempts) + "</td>" +
          "<td>" + esc(formatMs(task.lease_ttl_ms)) + "</td>" +
          "<td>" + esc(formatTime(task.updated_at)) + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderQueue(data) {
    var counts = data.status_counts || {};
    var stream = data.stream || {};
    var group = stream.group || null;
    var consumers = stream.consumers || [];
    var dlq = data.dlq || {};
    els.queueSummary.textContent = "活跃任务 " + data.total_active + " · Stream 长度 " + (stream.length || 0);

    var chipDefs = [
      { key: "active", label: "全部活跃", value: data.total_active },
      { key: "queued", label: "排队中", value: counts.queued || 0 },
      { key: "expanding", label: "解析中", value: counts.expanding || 0 },
      { key: "running", label: "运行中", value: counts.running || 0 },
      { key: "uploading", label: "上传中", value: counts.uploading || 0 },
    ];
    els.queueChips.innerHTML = chipDefs
      .map(function (chip) {
        return (
          '<span class="chip chip-' + chip.key + '"><span class="dot"></span>' +
          esc(chip.label) + " <b>" + esc(chip.value) + "</b></span>"
        );
      })
      .join("");

    var consumerText = consumers.length
      ? consumers.map(function (c) {
          return c.name + " (pending " + c.pending + ", idle " + formatMs(c.idle_ms) + ")";
        }).join(", ")
      : "-";
    var miniCards = [
      { label: "Stream 历史长度", value: stream.length || 0 },
      { label: "消费组", value: group ? group.name : "未创建" },
      { label: "消费组 Lag", value: group && group.lag !== null && group.lag !== undefined ? group.lag : "-" },
      { label: "消费组 Pending", value: group ? group.pending : "-" },
      { label: "消费者数量", value: group ? group.consumers : "-" },
      { label: "Last Delivered ID", value: group ? (group.last_delivered_id || "-") : "-" },
      { label: "消费者明细", value: consumerText },
    ];
    els.streamGrid.innerHTML = miniCards
      .map(function (card) {
        return (
          '<div class="mini-card"><div class="label">' + esc(card.label) + "</div>" +
          '<div class="value">' + esc(card.value) + "</div></div>"
        );
      })
      .join("");

    var waiting = data.waiting || [];
    if (!waiting.length) {
      els.waitingBody.innerHTML = '<tr><td colspan="5" class="empty">当前没有排队或解析中的任务</td></tr>';
    } else {
      els.waitingBody.innerHTML = waiting
        .map(function (task) {
          return (
            "<tr>" +
            '<td><span class="mono">' + esc(task.id) + "</span></td>" +
            "<td>" + (task.kind === "batch" ? "批次" : "条目") + "</td>" +
            "<td>" + statusBadge(task.status) + "</td>" +
            "<td>" + titleAndUrl(task.title, task.url) + "</td>" +
            "<td>" + esc(formatTime(task.created_at)) + "</td>" +
            "</tr>"
          );
        })
        .join("");
    }

    var recentDlq = dlq.recent || [];
    if (!recentDlq.length) {
      els.dlqBody.innerHTML = '<tr><td colspan="3" class="empty">暂无死信记录</td></tr>';
    } else {
      els.dlqBody.innerHTML = recentDlq
        .map(function (entry) {
          return (
            "<tr>" +
            '<td><span class="mono">' + esc(entry.task_id || "-") + '</span><div class="sub-line">' + esc(entry.message_id) + "</div></td>" +
            '<td><div class="ellipsis">' + esc(entry.error || "-") + "</div></td>" +
            "<td>" + esc(formatTime(entry.finished_at)) + "</td>" +
            "</tr>"
          );
        })
        .join("");
    }
  }

  function renderHistory(data) {
    state.historyPage = data.page || 0;
    state.historyTotalPages = data.total_pages || 0;
    var totalPages = Math.max(1, data.total_pages || 0);
    els.historySummary.textContent = "共 " + data.total + " 条 · 第 " + (data.page + 1) + "/" + totalPages + " 页";
    els.historyPageInfo.textContent = "第 " + (data.page + 1) + " / " + totalPages + " 页";
    els.historyPrev.disabled = data.page <= 0;
    els.historyNext.disabled = !data.total_pages || data.page + 1 >= data.total_pages;
    var items = data.items || [];
    if (!items.length) {
      els.historyBody.innerHTML = '<tr><td colspan="5" class="empty">暂无历史记录</td></tr>';
      return;
    }
    els.historyBody.innerHTML = items
      .map(function (item) {
        return (
          "<tr>" +
          '<td><span class="mono">' + esc(item.id) + "</span></td>" +
          "<td>" + statusBadge(item.status) + "</td>" +
          "<td>" + titleAndUrl(item.title, item.url) + "</td>" +
          "<td>" + esc(item.quality || "-") + "</td>" +
          "<td>" + esc(formatTime(item.finished_at)) + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderStats(data) {
    var items = [
      { k: "活跃任务", v: data.active_tasks },
      { k: "历史总数", v: data.history_total },
      { k: "死信长度", v: data.dlq_length },
    ];
    var stats = data.stats || {};
    Object.keys(stats).sort().forEach(function (key) {
      items.push({ k: STAT_LABELS[key] || key, v: stats[key] });
    });
    els.statsGrid.innerHTML = items
      .map(function (item) {
        return (
          '<div class="stat-item"><div class="k">' + esc(item.k) + "</div>" +
          '<div class="v">' + esc(item.v) + "</div></div>"
        );
      })
      .join("");
  }

  function handleError(error) {
    if (error && error.status === 401) {
      setConnection("error", "需要访问 Token");
      els.tokenInput.classList.add("invalid");
      els.lastUpdated.textContent = "API 需要有效 Token";
      return;
    }
    setConnection("error", "连接失败");
    els.lastUpdated.textContent = "刷新失败：" + (error && error.message ? error.message : "未知错误");
  }

  async function loadNodeTasks() {
    if (!state.selectedNode) {
      renderNodeTasksEmpty();
      return;
    }
    try {
      var data = await api("/api/nodes/" + encodeURIComponent(state.selectedNode) + "/tasks");
      renderNodeTasks(data);
    } catch (err) {
      if (err.status === 404) {
        renderNodeTasksEmpty("节点不存在或已下线");
        return;
      }
      throw err;
    }
  }

  async function loadHistory() {
    try {
      var data = await api(
        "/api/history?page=" + state.historyPage + "&page_size=" + state.historyPageSize
      );
      renderHistory(data);
    } catch (err) {
      handleError(err);
    }
  }

  function scheduleNext() {
    if (state.timer) {
      clearTimeout(state.timer);
      state.timer = null;
    }
    if (!els.autoRefresh.checked) return;
    state.timer = setTimeout(function () {
      refreshAll();
    }, state.interval);
  }

  async function refreshAll() {
    if (state.refreshing) return;
    state.refreshing = true;
    try {
      var overview = await api("/api/overview");
      state.interval = Math.max(1000, Number(overview.refresh_interval || 2) * 1000);
      renderOverview(overview);
      var results = await Promise.all([
        api("/api/nodes"),
        api("/api/queue"),
        api("/api/history?page=" + state.historyPage + "&page_size=" + state.historyPageSize),
        api("/api/stats"),
      ]);
      renderNodes(results[0]);
      renderQueue(results[1]);
      renderHistory(results[2]);
      renderStats(results[3]);
      if (state.selectedNode) {
        await loadNodeTasks();
      } else {
        renderNodeTasksEmpty();
      }
      setConnection("ok", "已连接");
      els.tokenInput.classList.remove("invalid");
      els.lastUpdated.textContent = "最后刷新 " + new Date().toLocaleTimeString("zh-CN", { hour12: false });
    } catch (err) {
      handleError(err);
    } finally {
      state.refreshing = false;
      scheduleNext();
    }
  }

  function bindEvents() {
    els.tokenInput.value = state.token;

    els.tokenSave.addEventListener("click", function () {
      state.token = els.tokenInput.value.trim();
      if (state.token) {
        localStorage.setItem(TOKEN_KEY, state.token);
      } else {
        localStorage.removeItem(TOKEN_KEY);
      }
      els.tokenInput.classList.remove("invalid");
      refreshAll();
    });

    els.tokenClear.addEventListener("click", function () {
      state.token = "";
      els.tokenInput.value = "";
      localStorage.removeItem(TOKEN_KEY);
      els.tokenInput.classList.remove("invalid");
      refreshAll();
    });

    els.tokenInput.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        els.tokenSave.click();
      }
    });

    els.autoRefresh.addEventListener("change", function () {
      if (els.autoRefresh.checked) {
        refreshAll();
      } else {
        scheduleNext();
      }
    });

    els.refreshNow.addEventListener("click", function () {
      refreshAll();
    });

    els.nodesBody.addEventListener("click", function (event) {
      var row = event.target.closest("tr[data-node-id]");
      if (!row) return;
      var nodeId = row.getAttribute("data-node-id");
      if (!nodeId) return;
      state.selectedNode = nodeId;
      var rows = els.nodesBody.querySelectorAll("tr[data-node-id]");
      for (var i = 0; i < rows.length; i += 1) {
        rows[i].classList.toggle("selected", rows[i].getAttribute("data-node-id") === nodeId);
      }
      loadNodeTasks().catch(handleError);
    });

    els.historyPrev.addEventListener("click", function () {
      if (state.historyPage > 0) {
        state.historyPage -= 1;
        loadHistory();
      }
    });

    els.historyNext.addEventListener("click", function () {
      if (state.historyPage + 1 < state.historyTotalPages) {
        state.historyPage += 1;
        loadHistory();
      }
    });
  }

  bindEvents();
  renderNodeTasksEmpty();
  refreshAll();
})();
