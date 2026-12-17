const state = {
  view: "today",
  search: "",
  routingMode: "auto",
  routingInitialized: false,
  theme: localStorage.getItem("relay_theme") || "light",
  copilotOpen: true,
  traceOpen: false,
  planOpen: false,
  isOffline: false,
  pendingSyncCount: 0,
  modalKind: "task",
  editing: null,
  focus: {
    taskId: null,
    title: "",
    secondsLeft: 25 * 60,
    running: false,
    timerHandle: null,
  },
  dismissedAlerts: JSON.parse(localStorage.getItem("relay_dismissed_alerts") || "{}"),
  data: {
    health: {},
    today: { overdue_reminders: [], today_reminders: [], upcoming_reminders: [], open_tasks: [], recent_notes: [], counts: {} },
    tasks: [],
    reminders: [],
    notes: [],
    audit: [],
    traces: [],
    ingest_batches: [],
    brief: { overdue_count: 0, upcoming_count: 0, open_task_count: 0, collisions: [], schedule_blocks: [] },
    history: [],
  },
  cmdItems: [],
  cmdIdx: 0,
  semanticResults: [],
};

const workspaceContent = document.getElementById("workspaceContent");
const viewTitle = document.getElementById("viewTitle");
const viewSubtitle = document.getElementById("viewSubtitle");
const workspaceSearch = document.getElementById("workspaceSearch");
const routingModeSelect = document.getElementById("routingModeSelect");
const routerStatusLabel = document.getElementById("routerStatusLabel");
const privacyDot = document.getElementById("privacyDot");
const themeToggleBtn = document.getElementById("themeToggleBtn");
const copilotPane = document.getElementById("copilotPane");
const copilotToggleBtn = document.getElementById("copilotToggleBtn");
const copilotMessages = document.getElementById("copilotMessages");
const copilotForm = document.getElementById("copilotForm");
const copilotInput = document.getElementById("copilotInput");
const copilotSendBtn = document.getElementById("copilotSendBtn");
const traceDrawer = document.getElementById("traceDrawer");
const traceToggleBtn = document.getElementById("traceToggleBtn");
const traceList = document.getElementById("traceList");
const itemModalBackdrop = document.getElementById("itemModalBackdrop");
const itemModal = document.getElementById("itemModal");
const itemModalTitle = document.getElementById("itemModalTitle");
const modalTypeSwitch = document.getElementById("modalTypeSwitch");
const modalFields = document.getElementById("modalFields");
const cmdBackdrop = document.getElementById("cmdBackdrop");
const cmdModal = document.getElementById("cmdModal");
const cmdInput = document.getElementById("cmdInput");
const cmdResults = document.getElementById("cmdResults");
const ingestBackdrop = document.getElementById("ingestBackdrop");
const ingestModal = document.getElementById("ingestModal");
const ingestForm = document.getElementById("ingestForm");
const ingestDropZone = document.getElementById("ingestDropZone");
const ingestFileInput = document.getElementById("ingestFileInput");
const ingestDropPrompt = document.getElementById("ingestDropPrompt");
const ingestFilePill = document.getElementById("ingestFilePill");
const ingestFileName = document.getElementById("ingestFileName");
const ingestTextInput = document.getElementById("ingestTextInput");
const ingestDedupCheck = document.getElementById("ingestDedupCheck");
const ingestFeedback = document.getElementById("ingestFeedback");
const ingestRecentList = document.getElementById("ingestRecentList");
const ingestSubmitBtn = document.getElementById("ingestSubmitBtn");
const focusWidget = document.getElementById("focusWidget");
const focusTaskTitle = document.getElementById("focusTaskTitle");
const focusTimeDisplay = document.getElementById("focusTimeDisplay");
const focusPauseBtn = document.getElementById("focusPauseBtn");
const alertsPermBtn = document.getElementById("alertsPermBtn");
const alertToastContainer = document.getElementById("alertToastContainer");
const xrayForm = document.getElementById("xrayForm");
const xrayInput = document.getElementById("xrayInput");
const xrayResult = document.getElementById("xrayResult");
const offlineBanner = document.getElementById("offlineBanner");
const offlineBannerText = document.getElementById("offlineBannerText");
const retrySyncBtn = document.getElementById("retrySyncBtn");
const installAppBtn = document.getElementById("installAppBtn");
let selectedIngestFile = null;
let cmdSemanticTimer = null;
let deferredInstallPrompt = null;

const Motion = {
  get ok() {
    return typeof window.gsap !== "undefined";
  },
  fadeIn(el, y = 8) {
    if (!this.ok || !el) return;
    window.gsap.fromTo(
      el,
      { opacity: 0, y },
      { opacity: 1, y: 0, duration: 0.22, ease: "power2.out", clearProps: "transform,opacity" }
    );
  },
  staggerList(container) {
    if (!this.ok || !container) return;
    const rows = container.querySelectorAll(".row-card, .note-card");
    if (!rows.length) return;
    window.gsap.killTweensOf(rows);
    window.gsap.fromTo(
      rows,
      { opacity: 0, y: 8 },
      { opacity: 1, y: 0, duration: 0.22, stagger: 0.025, ease: "power2.out", clearProps: "transform,opacity" }
    );
  },
  openOverlay(backdrop, modal) {
    backdrop.classList.remove("hidden");
    backdrop.setAttribute("aria-hidden", "false");
    if (!this.ok) return;
    window.gsap.fromTo(backdrop, { opacity: 0 }, { opacity: 1, duration: 0.15 });
    window.gsap.fromTo(
      modal,
      { opacity: 0, y: 10, scale: 0.98 },
      { opacity: 1, y: 0, scale: 1, duration: 0.2, ease: "power2.out", clearProps: "transform,opacity" }
    );
  },
  closeOverlay(backdrop, modal) {
    if (!this.ok) {
      backdrop.classList.add("hidden");
      backdrop.setAttribute("aria-hidden", "true");
      return;
    }
    window.gsap.to(modal, {
      opacity: 0,
      y: 6,
      scale: 0.98,
      duration: 0.14,
      onComplete: () => {
        backdrop.classList.add("hidden");
        backdrop.setAttribute("aria-hidden", "true");
      },
    });
  },
};

function escapeHtml(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function renderSafeMarkdown(raw) {
  const lines = escapeHtml(raw).split("\n");
  let html = "";
  let inList = false;
  for (const line of lines) {
    const formatted = line
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
    if (formatted.startsWith("- ") || formatted.startsWith("* ")) {
      if (!inList) {
        html += "<ul>";
        inList = true;
      }
      html += `<li>${formatted.slice(2)}</li>`;
    } else {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      if (formatted.startsWith("### ")) html += `<h4>${formatted.slice(4)}</h4>`;
      else if (formatted.startsWith("## ") || formatted.startsWith("# "))
        html += `<h4>${formatted.replace(/^#+\s*/, "")}</h4>`;
      else if (formatted.trim()) html += `<p>${formatted}</p>`;
    }
  }
  if (inList) html += "</ul>";
  return html || "<p></p>";
}

function formatRelativeDate(isoStr) {
  if (!isoStr) return "";
  const target = new Date(isoStr);
  if (Number.isNaN(target.getTime())) return isoStr;

  const now = new Date();
  const diffMs = target.getTime() - now.getTime();
  const diffMin = Math.round(diffMs / 60000);

  const timeLabel = target.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const todayStr = now.toDateString();
  const tomorrow = new Date(now);
  tomorrow.setDate(now.getDate() + 1);
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);

  if (Math.abs(diffMin) < 1) return "Just now";
  if (diffMin > 0 && diffMin < 60) return `In ${diffMin}m`;
  if (diffMin < 0 && diffMin > -60) return `${Math.abs(diffMin)}m ago`;
  if (target.toDateString() === todayStr) return `Today, ${timeLabel}`;
  if (target.toDateString() === tomorrow.toDateString()) return `Tomorrow, ${timeLabel}`;
  if (target.toDateString() === yesterday.toDateString()) return `Yesterday, ${timeLabel}`;
  return target.toLocaleDateString([], { month: "short", day: "numeric" }) + `, ${timeLabel}`;
}

async function updateOfflineBanner() {
  const outbox = window.RelayOffline ? await window.RelayOffline.getOutbox() : [];
  state.pendingSyncCount = outbox.length;
  if (!state.isOffline && outbox.length === 0) {
    offlineBanner.classList.add("hidden");
    return;
  }
  offlineBanner.classList.remove("hidden");
  if (state.isOffline) {
    offlineBannerText.textContent = outbox.length
      ? `Offline Mode · Showing cached workspace · ${outbox.length} change(s) queued to sync`
      : "Offline Mode · Server unreachable (showing cached IndexedDB workspace)";
  } else {
    offlineBannerText.textContent = `Reconnected · ${outbox.length} queued change(s) pending sync`;
  }
}

async function api(path, options = {}) {
  const method = String(options.method || "GET").toUpperCase();
  const isMutation = ["POST", "PATCH", "DELETE"].includes(method);

  try {
    if (!navigator.onLine && isMutation && window.RelayOffline) {
      throw new TypeError("Browser is offline");
    }
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || `Request failed (${resp.status})`);
    if (state.isOffline) {
      state.isOffline = false;
      await updateOfflineBanner();
    }
    return data;
  } catch (err) {
    const isNetworkErr = err instanceof TypeError || !navigator.onLine;
    if (isNetworkErr && isMutation && window.RelayOffline) {
      let body = {};
      if (typeof options.body === "string" && options.body) {
        try {
          body = JSON.parse(options.body);
        } catch {
          body = {};
        }
      }
      const res = await window.RelayOffline.applyOfflineMutation(state.data, method, path, body);
      state.isOffline = true;
      state.data = res.snapshot;
      await updateOfflineBanner();
      return res.response;
    }
    throw err;
  }
}

function applyTheme(theme) {
  state.theme = theme;
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("relay_theme", theme);
  themeToggleBtn.textContent = theme === "light" ? "☾ Dark" : "☀ Light";
}

function updateSidebarCounts() {
  const openTasks = state.data.tasks.filter((t) => t.status !== "done").length;
  const activeRems = state.data.reminders.filter((r) => !r.is_done).length;
  const overdue = state.data.reminders.filter((r) => r.is_overdue).length;
  const activeAudit = state.data.audit.filter((a) => !a.undone).length;

  document.getElementById("countToday").textContent = String(openTasks + activeRems);
  document.getElementById("countTasks").textContent = String(openTasks);
  document.getElementById("countReminders").textContent = String(activeRems);
  document.getElementById("countNotes").textContent = String(state.data.notes.length);
  document.getElementById("countActivity").textContent = String(activeAudit);

  const h = state.data.health;
  if (!state.routingInitialized && h.routing_mode) {
    state.routingMode = h.routing_mode;
    routingModeSelect.value = h.routing_mode;
    state.routingInitialized = true;
  }
  const cloudReady = h.cloud_configured ? `Cloud: ${h.cloud_provider}` : "Cloud: off";
  const localName = h.local_model ? `${h.local_provider} (${h.local_model})` : (h.local_provider || "local");
  if (state.isOffline) {
    routerStatusLabel.textContent = state.pendingSyncCount
      ? `Offline · IndexedDB (${state.pendingSyncCount} queued)`
      : "Offline · IndexedDB cache";
  } else {
    routerStatusLabel.textContent = `Local: ${localName} · ${cloudReady}`;
  }
  privacyDot.classList.toggle("cloud", state.routingMode === "cloud" && !!h.cloud_configured);
  if (overdue > 0) {
    document.title = `(${overdue}) Relay · Personal Workspace`;
  } else {
    document.title = "Relay · Personal Workspace";
  }
}

async function syncState({ renderChat = false } = {}) {
  let full = null;
  try {
    if (!navigator.onLine) throw new TypeError("Offline");
    if (window.RelayOffline) {
      await window.RelayOffline.flushOutbox();
    }
    const resp = await fetch("/api/state", { headers: { "Content-Type": "application/json" } });
    if (!resp.ok) throw new Error(`Request failed (${resp.status})`);
    full = await resp.json();
    state.isOffline = false;
    if (window.RelayOffline) {
      await window.RelayOffline.saveSnapshot(full);
    }
  } catch (err) {
    const isNetworkErr = err instanceof TypeError || !navigator.onLine || String(err.message || "").includes("Failed to fetch");
    if (isNetworkErr && window.RelayOffline) {
      const cached = await window.RelayOffline.getSnapshot();
      if (cached) {
        full = cached;
        state.isOffline = true;
      }
    }
    if (!full) return;
  }

  state.data = full;
  await updateOfflineBanner();
  updateSidebarCounts();
  renderCurrentView();
  checkDueReminderAlerts();
  if (state.traceOpen) renderTraces();
  if (renderChat && (full.history || []).length > 0) {
    copilotMessages.innerHTML = "";
    for (const msg of full.history) {
      appendCopilotMessage(msg.role, msg.content, msg.tool_events || [], msg.meta || {}, false);
    }
  }
}

function buildGoogleCalUrl(title, startIso, durationMin = 15, details = "", recurrence = "none") {
  const start = new Date(startIso);
  if (Number.isNaN(start.getTime())) return "";
  const end = new Date(start.getTime() + durationMin * 60000);
  const pad = (n) => String(n).padStart(2, "0");
  const fmt = (d) =>
    `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}T${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
  const params = new URLSearchParams({
    action: "TEMPLATE",
    text: title,
    dates: `${fmt(start)}/${fmt(end)}`,
    details: details || "Scheduled in Relay",
  });
  const rruleMap = {
    daily: "RRULE:FREQ=DAILY",
    weekdays: "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
    weekly: "RRULE:FREQ=WEEKLY",
  };
  if (rruleMap[recurrence]) {
    params.set("recur", rruleMap[recurrence]);
  }
  return `https://calendar.google.com/calendar/render?${params.toString()}`;
}

function playSoftChime() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(660, ctx.currentTime);
    osc.frequency.setValueAtTime(880, ctx.currentTime + 0.12);
    gain.gain.setValueAtTime(0.06, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.36);
  } catch {
    // Audio playback optional
  }
}

function renderTaskRow(t) {
  const checked = t.status === "done";
  const dueText = t.due_at ? formatRelativeDate(t.due_at) : "";
  const gcalUrl = !checked && t.due_at ? buildGoogleCalUrl(`[Task] ${t.title}`, t.due_at, 30) : "";
  const links = Array.isArray(t.related_notes) ? t.related_notes : [];
  const linksHtml = links.length
    ? `<div class="task-links">${links
        .map(
          (rn) =>
            `<button type="button" class="note-link-chip" onclick="openEditModal('note', ${rn.id})" title="Semantic match score: ${rn.score}">📎 ${escapeHtml(rn.title)}</button>`
        )
        .join("")}</div>`
    : "";

  return `
    <div class="row-card">
      <div class="row-left">
        <button class="check-btn ${checked ? "checked" : ""}" onclick="toggleTask(${t.id}, '${checked ? "todo" : "done"}')" aria-label="Toggle task">
          ${checked ? "✓" : ""}
        </button>
        <div class="row-content">
          <div class="row-title editable ${checked ? "done" : ""}" ondblclick="startInlineTaskEdit(this, ${t.id})" title="Double-click to rename">${escapeHtml(t.title)}</div>
          <div class="row-meta">
            <span class="badge ${escapeHtml(t.priority)}">${escapeHtml(t.priority)}</span>
            ${dueText ? `<span title="${escapeHtml(t.due_at)}">${escapeHtml(dueText)}</span>` : ""}
            ${t._offline_pending ? `<span class="badge queued">queued</span>` : ""}
          </div>
          ${linksHtml}
        </div>
      </div>
      <div class="row-actions">
        ${!checked ? `<button class="action-link" onclick="startFocusTimer(${t.id})" title="Start 25m focus session">▶ Focus</button>` : ""}
        ${gcalUrl ? `<a class="action-link" href="${gcalUrl}" target="_blank" rel="noopener noreferrer" title="Add to Google Calendar">GCal</a>` : ""}
        <button class="action-link" onclick="openEditModal('task', ${t.id})">Edit</button>
        <button class="action-link danger" onclick="deleteEntity('tasks', ${t.id})">Delete</button>
      </div>
    </div>
  `;
}

function renderReminderRow(r) {
  const rel = formatRelativeDate(r.remind_at);
  const rec = r.recurrence && r.recurrence !== "none" ? r.recurrence : "";
  const gcalUrl = !r.is_done ? buildGoogleCalUrl(r.message, r.remind_at, 15, "", rec || "none") : "";
  return `
    <div class="row-card ${r.is_overdue ? "overdue" : ""}">
      <div class="row-left">
        <button class="check-btn ${r.is_done ? "checked" : ""}" onclick="completeReminder(${r.id})" aria-label="Complete reminder">
          ${r.is_done ? "✓" : ""}
        </button>
        <div class="row-content">
          <div class="row-title ${r.is_done ? "done" : ""}">${escapeHtml(r.message)}</div>
          <div class="row-meta">
            <span title="${escapeHtml(r.remind_at)}">${r.is_overdue ? `Overdue · ${escapeHtml(rel)}` : escapeHtml(rel)}</span>
            ${rec ? `<span class="badge recur">↻ ${escapeHtml(rec)}</span>` : ""}
            ${r._offline_pending ? `<span class="badge queued">queued</span>` : ""}
          </div>
        </div>
      </div>
      <div class="row-actions">
        ${!r.is_done ? `<button class="action-link" onclick="snoozeReminder(${r.id}, 10)">+10m</button>` : ""}
        ${gcalUrl ? `<a class="action-link" href="${gcalUrl}" target="_blank" rel="noopener noreferrer" title="Add to Google Calendar">GCal</a>` : ""}
        <button class="action-link" onclick="openEditModal('reminder', ${r.id})">Edit</button>
        <button class="action-link danger" onclick="deleteEntity('reminders', ${r.id})">Delete</button>
      </div>
    </div>
  `;
}

function renderCurrentView() {
  const q = state.search.trim().toLowerCase();

  if (state.view === "today") {
    viewTitle.textContent = "Today";
    viewSubtitle.textContent = new Date().toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" });

    const overdue = state.data.reminders.filter((r) => r.is_overdue && (!q || r.message.toLowerCase().includes(q)));
    const upcoming = state.data.reminders.filter((r) => !r.is_done && !r.is_overdue && (!q || r.message.toLowerCase().includes(q)));
    const openTasks = state.data.tasks.filter((t) => t.status !== "done" && (!q || t.title.toLowerCase().includes(q)));
    const recentNotes = state.data.notes.filter((n) => !q || `${n.title} ${n.content}`.toLowerCase().includes(q)).slice(0, 4);
    const brief = state.data.brief || { collisions: [], schedule_blocks: [] };
    const collisionsHtml = (brief.collisions || [])
      .map((c) => `<div class="collision-banner">⚠ ${escapeHtml(c.summary)}</div>`)
      .join("");
    const planHtml =
      state.planOpen && (brief.schedule_blocks || []).length
        ? `<div class="plan-blocks">${brief.schedule_blocks
            .map(
              (b) => `
            <div class="plan-block-row">
              <div><span class="plan-time">${escapeHtml(b.label)}</span> · ${escapeHtml(b.title)}</div>
              <button type="button" class="action-link" onclick="startFocusTimer(${b.task_id})">▶ Start</button>
            </div>`
            )
            .join("")}</div>`
        : state.planOpen
          ? `<div class="router-meta">No open tasks left to schedule today.</div>`
          : "";

    workspaceContent.innerHTML = `
      <div class="brief-card">
        <div class="brief-top">
          <span class="brief-metrics">Daily Triage · ${openTasks.length} open task(s) · ${upcoming.length} upcoming · ${overdue.length} overdue</span>
          <div class="brief-actions">
            <button type="button" class="undo-inline" onclick="toggleDailyPlan()">${state.planOpen ? "Hide Plan" : "Plan My Day"}</button>
            <a href="/api/export/calendar.ics" download="relay-schedule.ics" class="undo-inline" style="text-decoration:none;">Export .ics</a>
          </div>
        </div>
        ${collisionsHtml}
        ${planHtml}
      </div>
      ${
        overdue.length
          ? `<div class="section-block">
               <div class="section-heading">Needs Attention (${overdue.length})</div>
               <div class="card-stack">${overdue.map(renderReminderRow).join("")}</div>
             </div>`
          : ""
      }
      <div class="section-block">
        <div class="section-heading">Upcoming Schedule (${upcoming.length})</div>
        <div class="card-stack">
          ${upcoming.length ? upcoming.slice(0, 6).map(renderReminderRow).join("") : `<div class="empty-box">No upcoming reminders. Ask Copilot to schedule one.</div>`}
        </div>
      </div>
      <div class="section-block">
        <div class="section-heading">Focus Tasks (${openTasks.length})</div>
        <div class="card-stack">
          ${openTasks.length ? openTasks.map(renderTaskRow).join("") : `<div class="empty-box">All tasks complete. Click "+ New" or ask Copilot to add one.</div>`}
        </div>
      </div>
      <div class="section-block">
        <div class="section-heading">Recent Notes</div>
        <div class="notes-grid">
          ${
            recentNotes.length
              ? recentNotes
                  .map(
                    (n) => `
              <div class="note-card">
                <div class="note-header">
                  <span class="note-title">${escapeHtml(n.title)}</span>
                  <button class="action-link" onclick="openEditModal('note', ${n.id})">Edit</button>
                </div>
                <div class="note-md">${renderSafeMarkdown(n.content)}</div>
                <div class="row-meta">${(n.tags || []).map((t) => `<span class="badge">#${escapeHtml(t)}</span>`).join("")}</div>
              </div>`
                  )
                  .join("")
              : `<div class="empty-box">No notes captured yet.</div>`
          }
        </div>
      </div>
    `;
    Motion.staggerList(workspaceContent);
    return;
  }

  if (state.view === "tasks") {
    viewTitle.textContent = "Tasks";
    viewSubtitle.textContent = "Double-click any title to edit inline";
    const items = state.data.tasks.filter((t) => !q || t.title.toLowerCase().includes(q));
    workspaceContent.innerHTML = items.length
      ? `<div class="card-stack">${items.map(renderTaskRow).join("")}</div>`
      : `<div class="empty-box">No tasks found.</div>`;
    Motion.staggerList(workspaceContent);
    return;
  }

  if (state.view === "reminders") {
    viewTitle.textContent = "Reminders";
    viewSubtitle.textContent = "Chronological timeline";
    const items = state.data.reminders.filter((r) => !q || r.message.toLowerCase().includes(q));
    workspaceContent.innerHTML = items.length
      ? `<div class="card-stack">${items.map(renderReminderRow).join("")}</div>`
      : `<div class="empty-box">No reminders found.</div>`;
    Motion.staggerList(workspaceContent);
    return;
  }

  if (state.view === "notes") {
    viewTitle.textContent = "Notes";
    viewSubtitle.textContent = "Full-text SQLite FTS5 search & Markdown";
    const items = state.data.notes.filter((n) => !q || `${n.title} ${n.content} ${(n.tags || []).join(" ")}`.toLowerCase().includes(q));
    workspaceContent.innerHTML = items.length
      ? `<div class="notes-grid">
          ${items
            .map(
              (n) => `
            <div class="note-card">
              <div>
                <div class="note-header">
                  <span class="note-title">${escapeHtml(n.title)}</span>
                  <div class="row-actions">
                    <button class="action-link" onclick="openEditModal('note', ${n.id})">Edit</button>
                    <button class="action-link danger" onclick="deleteEntity('notes', ${n.id})">Delete</button>
                  </div>
                </div>
                <div class="note-md">${renderSafeMarkdown(n.content)}</div>
              </div>
              <div class="row-meta">
                <span>${escapeHtml(formatRelativeDate(n.updated_at || n.created_at))}</span>
                ${(n.tags || []).map((t) => `<span class="badge">#${escapeHtml(t)}</span>`).join("")}
              </div>
            </div>`
            )
            .join("")}
         </div>`
      : `<div class="empty-box">No notes saved yet.</div>`;
    Motion.staggerList(workspaceContent);
    return;
  }

  viewTitle.textContent = "Activity Log";
  viewSubtitle.textContent = "Reversible audit history";
  const items = state.data.audit.filter((a) => !q || a.summary.toLowerCase().includes(q));
  workspaceContent.innerHTML = items.length
    ? `<div class="card-stack">
        ${items
          .map(
            (a) => `
          <div class="row-card">
            <div class="row-content">
              <div class="row-title ${a.undone ? "done" : ""}">${escapeHtml(a.summary)}</div>
              <div class="row-meta">
                <span class="badge">${escapeHtml(a.entity_type)}</span>
                <span>${escapeHtml(a.action)}</span>
                <span>${escapeHtml(formatRelativeDate(a.created_at))}</span>
                ${a.undone ? `<span class="badge">reverted</span>` : ""}
              </div>
            </div>
            ${!a.undone ? `<button class="undo-inline" onclick="undoAction(${a.id})">Undo</button>` : ""}
          </div>`
          )
          .join("")}
       </div>`
    : `<div class="empty-box">No recorded mutations yet.</div>`;
  Motion.staggerList(workspaceContent);
}

// Inline Task Rename
window.startInlineTaskEdit = (el, id) => {
  const task = state.data.tasks.find((t) => t.id === id);
  if (!task) return;
  const input = document.createElement("input");
  input.type = "text";
  input.className = "inline-title-input";
  input.value = task.title;
  el.replaceWith(input);
  input.focus();
  input.select();

  const commit = async () => {
    const nextTitle = input.value.trim();
    if (nextTitle && nextTitle !== task.title) {
      await api(`/api/tasks/${id}`, { method: "PATCH", body: JSON.stringify({ title: nextTitle }) });
    }
    await syncState();
  };
  input.addEventListener("blur", commit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") input.blur();
    if (e.key === "Escape") syncState();
  });
};

window.toggleTask = async (id, status) => {
  await api(`/api/tasks/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
  await syncState();
};

window.completeReminder = async (id) => {
  await api(`/api/reminders/${id}/complete`, { method: "POST" });
  removeAlertToast(id);
  await syncState();
};

window.snoozeReminder = async (id, minutes = 10) => {
  await api(`/api/reminders/${id}/snooze`, { method: "POST", body: JSON.stringify({ minutes }) });
  removeAlertToast(id);
  await syncState();
};

window.toggleDailyPlan = () => {
  state.planOpen = !state.planOpen;
  renderCurrentView();
};

// Focus Timer (25m Pomodoro)
function updateFocusDisplay() {
  if (!state.focus.taskId) {
    focusWidget.classList.add("hidden");
    return;
  }
  focusWidget.classList.remove("hidden");
  focusTaskTitle.textContent = state.focus.title;
  const mins = Math.floor(state.focus.secondsLeft / 60);
  const secs = state.focus.secondsLeft % 60;
  focusTimeDisplay.textContent = `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  focusPauseBtn.textContent = state.focus.running ? "Pause" : "Resume";
}

function stopFocusInterval() {
  if (state.focus.timerHandle) {
    clearInterval(state.focus.timerHandle);
    state.focus.timerHandle = null;
  }
}

window.startFocusTimer = (taskId, minutes = 25) => {
  const task = state.data.tasks.find((t) => t.id === taskId);
  if (!task) return;
  stopFocusInterval();
  state.focus.taskId = task.id;
  state.focus.title = task.title;
  state.focus.secondsLeft = minutes * 60;
  state.focus.running = true;
  updateFocusDisplay();
  Motion.fadeIn(focusWidget, 4);
  state.focus.timerHandle = setInterval(() => {
    if (!state.focus.running) return;
    if (state.focus.secondsLeft > 0) {
      state.focus.secondsLeft -= 1;
      updateFocusDisplay();
    } else {
      stopFocusInterval();
      state.focus.running = false;
      playSoftChime();
      focusTimeDisplay.textContent = "00:00";
    }
  }, 1000);
};

window.deleteEntity = async (resource, id) => {
  await api(`/api/${resource}/${id}`, { method: "DELETE" });
  await syncState();
};

window.undoAction = async (actionId = null) => {
  const qs = actionId ? `?action_id=${actionId}` : "";
  await api(`/api/undo${qs}`, { method: "POST" });
  await syncState();
};

// Copilot Messaging & Collapsible Execution Chips
function createExecChip(ev) {
  const chip = document.createElement("div");
  chip.className = "exec-chip";

  const head = document.createElement("div");
  head.className = "exec-chip-head";

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "exec-chip-trigger";
  const label = ev.label || ev.name;
  const ms = typeof ev.latency_ms === "number" ? ` · ${ev.latency_ms}ms` : "";
  trigger.textContent = `⚡ ${label}${ms} ▾`;

  const detail = document.createElement("div");
  detail.className = "exec-chip-detail hidden";
  detail.textContent = `Tool: ${ev.name}\nArgs: ${JSON.stringify(ev.arguments, null, 2)}\nResult: ${JSON.stringify(ev.result, null, 2)}`;

  trigger.onclick = () => {
    detail.classList.toggle("hidden");
  };
  head.appendChild(trigger);

  if (ev.action_id) {
    const undoBtn = document.createElement("button");
    undoBtn.type = "button";
    undoBtn.className = "undo-inline";
    undoBtn.textContent = "Undo";
    undoBtn.onclick = async () => {
      undoBtn.disabled = true;
      undoBtn.textContent = "Undone";
      await window.undoAction(ev.action_id);
    };
    head.appendChild(undoBtn);
  }

  chip.appendChild(head);
  chip.appendChild(detail);
  return chip;
}

function createApprovalCard(approval, container) {
  const card = document.createElement("div");
  card.className = "approval-card";
  card.innerHTML = `
    <div class="approval-title">Confirm Action: ${escapeHtml(approval.summary)}</div>
    <div class="approval-actions">
      <button type="button" class="btn-subtle js-cancel">Cancel</button>
      <button type="button" class="btn-danger js-confirm">Approve &amp; Delete</button>
    </div>
  `;

  card.querySelector(".js-cancel").onclick = async () => {
    card.remove();
    const res = await api(`/api/approvals/${approval.id}/reject`, { method: "POST" });
    appendCopilotMessage("assistant", res.reply, [], { route: "local", bytes_sent: 0, latency_ms: 0 });
    await syncState();
  };

  card.querySelector(".js-confirm").onclick = async () => {
    card.remove();
    const res = await api(`/api/approvals/${approval.id}/confirm`, { method: "POST" });
    appendCopilotMessage(
      "assistant",
      res.reply,
      res.tool_event ? [res.tool_event] : [],
      { route: "local", bytes_sent: 0, latency_ms: res.tool_event?.latency_ms || 0 }
    );
    await syncState();
  };

  container.appendChild(card);
}

function appendRoutePill(meta, container) {
  if (!meta || !meta.route) return;
  const pill = document.createElement("div");
  const isCloud = meta.route === "cloud";
  pill.className = `route-pill ${isCloud ? "cloud" : "local"}`;
  const piiText = meta.pii_count > 0 ? ` · ${meta.pii_count} PII scrubbed` : "";
  const bytesText = isCloud ? `${meta.bytes_sent || 0}B sent${piiText}` : "0B sent";
  const msText = typeof meta.latency_ms === "number" ? ` · ${meta.latency_ms}ms` : "";
  pill.textContent = `${isCloud ? "Cloud" : "Local"} · ${bytesText}${msText}`;
  pill.title = meta.reason || "";
  container.appendChild(pill);
}

function appendCopilotMessage(role, text, toolEvents = [], meta = {}, animate = true) {
  const msg = document.createElement("div");
  msg.className = `cp-msg ${role}`;

  if (role === "assistant" && toolEvents.length > 0) {
    const chips = document.createElement("div");
    chips.className = "exec-chips";
    for (const ev of toolEvents) chips.appendChild(createExecChip(ev));
    msg.appendChild(chips);
  }

  const bubble = document.createElement("div");
  bubble.className = "cp-bubble";
  bubble.textContent = text;
  msg.appendChild(bubble);

  if (role === "assistant" && meta?.pending_approval && meta.pending_approval.status === "pending") {
    createApprovalCard(meta.pending_approval, msg);
  }
  if (role === "assistant") appendRoutePill(meta, msg);

  copilotMessages.appendChild(msg);
  copilotMessages.scrollTop = copilotMessages.scrollHeight;
  if (animate) Motion.fadeIn(msg, 6);
}

async function streamToCopilot(text) {
  const msg = document.createElement("div");
  msg.className = "cp-msg assistant";

  const chips = document.createElement("div");
  chips.className = "exec-chips";
  msg.appendChild(chips);

  const bubble = document.createElement("div");
  bubble.className = "cp-bubble";
  bubble.textContent = "Routing...";
  msg.appendChild(bubble);

  copilotMessages.appendChild(msg);
  Motion.fadeIn(msg, 6);

  try {
    if (!navigator.onLine) throw new TypeError("Offline");
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, routing_mode: state.routingMode }),
    });
    if (!resp.ok) {
      bubble.textContent = "Request failed.";
      return;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let streamed = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const block of blocks) {
        let evType = "message";
        let dataStr = "";
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) evType = line.slice(6).trim();
          else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
        }
        if (!dataStr) continue;
        const ev = JSON.parse(dataStr);

        if (evType === "route") {
          bubble.textContent = ev.route === "cloud" ? "Thinking (cloud, PII scrubbed)..." : "Running locally...";
        } else if (evType === "tool_result") {
          chips.appendChild(createExecChip(ev));
          // Live-update center workspace the millisecond a tool finishes
          await syncState();
        } else if (evType === "approval_required") {
          createApprovalCard(ev.approval, msg);
        } else if (evType === "token") {
          streamed += ev.delta;
          bubble.textContent = streamed;
        } else if (evType === "done") {
          bubble.textContent = ev.reply;
          appendRoutePill(ev.meta, msg);
          await syncState();
        } else if (evType === "error") {
          bubble.textContent = `Error: ${ev.error}`;
        }
        copilotMessages.scrollTop = copilotMessages.scrollHeight;
      }
    }
  } catch (err) {
    const isNetworkErr = err instanceof TypeError || !navigator.onLine;
    if (isNetworkErr && window.RelayOffline) {
      state.isOffline = true;
      const off = await window.RelayOffline.handleOfflineCopilot(text, state.data);
      state.data = off.snapshot;
      for (const ev of off.tool_events || []) chips.appendChild(createExecChip(ev));
      bubble.textContent = off.reply;
      appendRoutePill(off.meta, msg);
      await updateOfflineBanner();
      updateSidebarCounts();
      renderCurrentView();
      copilotMessages.scrollTop = copilotMessages.scrollHeight;
      return;
    }
    bubble.textContent = err.message || "Request failed.";
  }
}

// Trace Drawer & Privacy X-Ray
function renderXRayResult(xray) {
  if (!xray) {
    xrayResult.classList.add("hidden");
    return;
  }
  const tokens = (xray.redactions || [])
    .map((r) => `<span class="xray-token">${escapeHtml(r.masked)} → ${escapeHtml(r.placeholder)}</span>`)
    .join(" ");
  xrayResult.innerHTML = `
    <div><strong>${xray.route === "cloud" ? "Cloud Route" : "Local Route (0B sent)"}</strong> · ${escapeHtml(xray.reason)}</div>
    ${tokens ? `<div>${tokens}</div>` : `<div class="router-meta">No PII patterns detected.</div>`}
    <div class="xray-diff">${escapeHtml(xray.scrubbed_preview || "")}</div>
  `;
  xrayResult.classList.remove("hidden");
}

function renderTraces() {
  const traces = state.data.traces || [];
  traceList.innerHTML = traces.length
    ? traces
        .map((t) => {
          const redactions = t.xray?.redactions || [];
          const xrayTokens = redactions
            .map((r) => `<span class="xray-token">${escapeHtml(r.masked)} → ${escapeHtml(r.placeholder)}</span>`)
            .join(" ");
          const xrayPreview =
            redactions.length && t.xray?.scrubbed_preview
              ? `<div class="xray-result"><div>${xrayTokens}</div><div class="xray-diff">${escapeHtml(t.xray.scrubbed_preview)}</div></div>`
              : "";
          return `
      <div class="trace-item">
        <div class="trace-item-top">
          <span>${t.route === "cloud" ? "Cloud Route" : "Local Route"} · ${escapeHtml(t.provider)}</span>
          <span>${t.latency_ms}ms · ${t.bytes_sent}B</span>
        </div>
        <div class="router-meta">${escapeHtml(t.reason)}</div>
        ${
          t.pii_count > 0
            ? `<div class="row-meta"><span class="badge medium">${t.pii_count} PII intercepted (${escapeHtml((t.pii_types || []).join(", "))})</span></div>`
            : ""
        }
        ${xrayPreview}
        <div class="trace-code">${escapeHtml(JSON.stringify(t.steps, null, 2))}</div>
      </div>`;
        })
        .join("")
    : `<div class="empty-box">Send a message in Copilot to inspect live routing, Privacy X-Ray diffs, and tool traces.</div>`;
}

function setTraceOpen(open) {
  state.traceOpen = open;
  traceDrawer.classList.toggle("hidden", !open);
  traceDrawer.setAttribute("aria-hidden", String(!open));
  traceToggleBtn.classList.toggle("active-toggle", open);
  if (open) {
    renderTraces();
    Motion.fadeIn(traceDrawer, 0);
  }
}

function setCopilotOpen(open) {
  state.copilotOpen = open;
  copilotPane.classList.toggle("hidden", !open);
  copilotToggleBtn.classList.toggle("active-toggle", open);
}

traceToggleBtn.onclick = () => setTraceOpen(!state.traceOpen);
document.getElementById("closeTraceBtn").onclick = () => setTraceOpen(false);

// Collapse / Toggle Copilot
document.getElementById("collapseCopilotBtn").onclick = () => setCopilotOpen(false);
copilotToggleBtn.onclick = () => {
  if (state.traceOpen) {
    setTraceOpen(false);
    setCopilotOpen(true);
    return;
  }
  setCopilotOpen(!state.copilotOpen);
};

// Create / Edit Modal
function renderModalFields(kind, existing = null) {
  if (kind === "task") {
    const due = existing?.due_at ? existing.due_at.slice(0, 16) : "";
    modalFields.innerHTML = `
      <div class="field"><label>Title</label><input name="title" required value="${escapeHtml(existing?.title || "")}" placeholder="Prepare final slides" /></div>
      <div class="field"><label>Priority</label><select name="priority">
        <option value="high" ${existing?.priority === "high" ? "selected" : ""}>High</option>
        <option value="medium" ${!existing || existing?.priority === "medium" ? "selected" : ""}>Medium</option>
        <option value="low" ${existing?.priority === "low" ? "selected" : ""}>Low</option>
      </select></div>
      <div class="field"><label>Due Date (optional)</label><input name="due_at" type="datetime-local" value="${escapeHtml(due)}" /></div>
    `;
  } else if (kind === "reminder") {
    const soon = new Date(Date.now() + 15 * 60000);
    const localIso = new Date(soon.getTime() - soon.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    const val = existing?.remind_at ? existing.remind_at.slice(0, 16) : localIso;
    const rec = existing?.recurrence || "none";
    modalFields.innerHTML = `
      <div class="field"><label>Message</label><input name="message" required value="${escapeHtml(existing?.message || "")}" placeholder="Review presentation notes" /></div>
      <div class="field"><label>When</label><input name="remind_at" type="datetime-local" required value="${escapeHtml(val)}" /></div>
      <div class="field"><label>Repeat</label><select name="recurrence">
        <option value="none" ${rec === "none" ? "selected" : ""}>Does not repeat</option>
        <option value="daily" ${rec === "daily" ? "selected" : ""}>Daily</option>
        <option value="weekdays" ${rec === "weekdays" ? "selected" : ""}>Weekdays (Mon–Fri)</option>
        <option value="weekly" ${rec === "weekly" ? "selected" : ""}>Weekly</option>
      </select></div>
    `;
  } else {
    modalFields.innerHTML = `
      <div class="field"><label>Title</label><input name="title" required value="${escapeHtml(existing?.title || "")}" placeholder="Project Idea" /></div>
      <div class="field"><label>Content (Markdown)</label><textarea name="content" rows="4" required placeholder="- Bullet point...">${escapeHtml(existing?.content || "")}</textarea></div>
      <div class="field"><label>Tags</label><input name="tags" value="${escapeHtml((existing?.tags || []).join(", "))}" placeholder="presentation, school" /></div>
    `;
  }
}

window.openEditModal = (kind, id) => {
  const source = kind === "task" ? state.data.tasks : kind === "reminder" ? state.data.reminders : state.data.notes;
  const item = source.find((x) => x.id === id);
  if (!item) return;
  state.modalKind = kind;
  state.editing = { kind, id };
  itemModalTitle.textContent = `Edit ${kind.charAt(0).toUpperCase() + kind.slice(1)}`;
  modalTypeSwitch.classList.add("hidden");
  renderModalFields(kind, item);
  Motion.openOverlay(itemModalBackdrop, itemModal);
};

document.getElementById("newItemBtn").onclick = () => {
  state.editing = null;
  itemModalTitle.textContent = "New Item";
  modalTypeSwitch.classList.remove("hidden");
  renderModalFields(state.modalKind);
  Motion.openOverlay(itemModalBackdrop, itemModal);
};

document.getElementById("closeModalBtn").onclick = () => Motion.closeOverlay(itemModalBackdrop, itemModal);
document.getElementById("cancelModalBtn").onclick = () => Motion.closeOverlay(itemModalBackdrop, itemModal);
itemModalBackdrop.onclick = (e) => {
  if (e.target === itemModalBackdrop) Motion.closeOverlay(itemModalBackdrop, itemModal);
};

document.querySelectorAll(".seg-btn").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.modalKind = btn.dataset.kind;
    renderModalFields(state.modalKind);
  };
});

document.getElementById("itemForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const ed = state.editing;
  if (state.modalKind === "task") {
    const payload = { title: fd.get("title"), priority: fd.get("priority"), due_at: fd.get("due_at") || null };
    if (ed) await api(`/api/tasks/${ed.id}`, { method: "PATCH", body: JSON.stringify(payload) });
    else await api("/api/tasks", { method: "POST", body: JSON.stringify(payload) });
  } else if (state.modalKind === "reminder") {
    const payload = {
      message: fd.get("message"),
      remind_at: fd.get("remind_at"),
      recurrence: fd.get("recurrence") || "none",
    };
    if (ed) await api(`/api/reminders/${ed.id}`, { method: "PATCH", body: JSON.stringify(payload) });
    else await api("/api/reminders", { method: "POST", body: JSON.stringify(payload) });
  } else {
    const tags = String(fd.get("tags") || "").split(",").map((s) => s.trim()).filter(Boolean);
    const payload = { title: fd.get("title"), content: fd.get("content"), tags };
    if (ed) await api(`/api/notes/${ed.id}`, { method: "PATCH", body: JSON.stringify(payload) });
    else await api("/api/notes", { method: "POST", body: JSON.stringify(payload) });
  }
  Motion.closeOverlay(itemModalBackdrop, itemModal);
  await syncState();
});

// Command Bar (Ctrl+K)
function switchView(view) {
  state.view = view;
  document.querySelectorAll(".nav-item").forEach((n) => n.classList.toggle("active", n.dataset.view === view));
  renderCurrentView();
}

function buildCmdItems(query) {
  const q = query.trim().toLowerCase();
  const items = [
    { label: "Go to Today", meta: "View", run: () => switchView("today") },
    { label: "Go to Tasks", meta: "View", run: () => switchView("tasks") },
    { label: "Go to Reminders", meta: "View", run: () => switchView("reminders") },
    { label: "Go to Notes", meta: "View", run: () => switchView("notes") },
    { label: "Go to Activity Log", meta: "View", run: () => switchView("activity") },
    { label: "Import WhatsApp Chat, PDF or Image", meta: "Action", run: () => openIngestModal() },
    { label: "Export Schedule (.ics / Google Calendar)", meta: "Action", run: () => { window.location.href = "/api/export/calendar.ics"; } },
    { label: "Toggle Trace & Privacy X-Ray", meta: "Action", run: () => traceToggleBtn.click() },
    ...state.data.tasks.map((t) => ({ label: t.title, meta: `Task · ${t.priority}`, run: () => openEditModal("task", t.id) })),
    ...state.data.reminders.map((r) => ({ label: r.message, meta: `Reminder · ${formatRelativeDate(r.remind_at)}`, run: () => openEditModal("reminder", r.id) })),
    ...state.data.notes.map((n) => ({ label: n.title, meta: "Note", run: () => openEditModal("note", n.id) })),
  ];
  const filtered = q ? items.filter((x) => `${x.label} ${x.meta}`.toLowerCase().includes(q)) : items;
  if (!q || !state.semanticResults.length) return filtered.slice(0, 10);

  const seenLabels = new Set(filtered.map((i) => i.label.toLowerCase()));
  const sem = state.semanticResults
    .filter((hit) => !seenLabels.has(hit.title.toLowerCase()))
    .map((hit) => ({
      label: hit.title,
      meta: `Semantic ${hit.entity_type} · ${Math.round(hit.score * 100)}%`,
      run: () => openEditModal(hit.entity_type, hit.id),
    }));
  return [...filtered, ...sem].slice(0, 12);
}

function renderCmd() {
  state.cmdItems = buildCmdItems(cmdInput.value);
  state.cmdIdx = Math.min(state.cmdIdx, Math.max(0, state.cmdItems.length - 1));
  cmdResults.innerHTML = state.cmdItems.length
    ? state.cmdItems
        .map(
          (item, i) => `
      <button type="button" class="cmd-row ${i === state.cmdIdx ? "selected" : ""}" data-idx="${i}">
        <span>${escapeHtml(item.label)}</span>
        <span class="badge">${escapeHtml(item.meta)}</span>
      </button>`
        )
        .join("")
    : `<div class="empty-box">No matching items.</div>`;

  cmdResults.querySelectorAll(".cmd-row").forEach((btn) => {
    btn.onclick = () => {
      const idx = Number(btn.dataset.idx);
      Motion.closeOverlay(cmdBackdrop, cmdModal);
      state.cmdItems[idx]?.run();
    };
  });
}

function openCmdBar() {
  cmdInput.value = "";
  state.cmdIdx = 0;
  renderCmd();
  Motion.openOverlay(cmdBackdrop, cmdModal);
  setTimeout(() => cmdInput.focus(), 40);
}

document.getElementById("cmdBarBtn").onclick = openCmdBar;
cmdBackdrop.onclick = (e) => {
  if (e.target === cmdBackdrop) Motion.closeOverlay(cmdBackdrop, cmdModal);
};
cmdInput.addEventListener("input", () => {
  state.cmdIdx = 0;
  state.semanticResults = [];
  renderCmd();
  const q = cmdInput.value.trim();
  clearTimeout(cmdSemanticTimer);
  if (q.length >= 3) {
    cmdSemanticTimer = setTimeout(async () => {
      try {
        const res = await api(`/api/semantic/search?q=${encodeURIComponent(q)}&limit=5`);
        if (cmdInput.value.trim() === q) {
          state.semanticResults = res.results || [];
          renderCmd();
        }
      } catch {
        // Ignore transient semantic search failure
      }
    }, 120);
  }
});
cmdInput.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown") {
    e.preventDefault();
    state.cmdIdx = Math.min(state.cmdItems.length - 1, state.cmdIdx + 1);
    renderCmd();
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    state.cmdIdx = Math.max(0, state.cmdIdx - 1);
    renderCmd();
  } else if (e.key === "Enter") {
    e.preventDefault();
    const chosen = state.cmdItems[state.cmdIdx];
    if (chosen) {
      Motion.closeOverlay(cmdBackdrop, cmdModal);
      chosen.run();
    }
  }
});

// Event Wiring
document.querySelectorAll(".nav-item").forEach((btn) => {
  btn.onclick = () => switchView(btn.dataset.view);
});

workspaceSearch.addEventListener("input", (e) => {
  state.search = e.target.value;
  renderCurrentView();
});

routingModeSelect.addEventListener("change", (e) => {
  state.routingMode = e.target.value;
  updateSidebarCounts();
});

themeToggleBtn.onclick = () => {
  applyTheme(state.theme === "light" ? "dark" : "light");
};

document.querySelectorAll(".suggestion-pill").forEach((btn) => {
  btn.onclick = () => {
    copilotInput.value = btn.dataset.prompt;
    copilotInput.focus();
  };
});

document.getElementById("clearChatBtn").onclick = async () => {
  await api("/api/history", { method: "DELETE" });
  copilotMessages.innerHTML = "";
  appendCopilotMessage("assistant", "Conversation cleared. Workspace items remain saved.");
  await syncState();
};

copilotForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = copilotInput.value.trim();
  if (!text) return;
  copilotInput.value = "";
  appendCopilotMessage("user", text);
  copilotSendBtn.disabled = true;
  try {
    await streamToCopilot(text);
  } finally {
    copilotSendBtn.disabled = false;
    copilotInput.focus();
  }
});

function setIngestFile(file) {
  selectedIngestFile = file || null;
  if (file) {
    const kb = Math.max(1, Math.round(file.size / 1024));
    ingestFileName.textContent = `${file.name} (${kb} KB)`;
    ingestDropPrompt.classList.add("hidden");
    ingestFilePill.classList.remove("hidden");
  } else {
    ingestFileInput.value = "";
    ingestDropPrompt.classList.remove("hidden");
    ingestFilePill.classList.add("hidden");
  }
}

function renderRecentIngestBatches() {
  const batches = state.data.ingest_batches || [];
  ingestRecentList.innerHTML = batches
    .slice(0, 3)
    .map(
      (b) => `
      <div class="ingest-recent-item">
        <span>${escapeHtml(b.source_name)}</span>
        <span>${b.new_messages} new · ${b.skipped_messages} skipped · ${b.items_created} created</span>
      </div>`
    )
    .join("");
}

function openIngestModal() {
  setIngestFile(null);
  ingestTextInput.value = "";
  ingestFeedback.classList.add("hidden");
  ingestFeedback.classList.remove("ok", "err");
  renderRecentIngestBatches();
  Motion.openOverlay(ingestBackdrop, ingestModal);
}

async function runWhatsAppIngest({ file = null, text = "", ignoreHistory = false }) {
  const formData = new FormData();
  if (file) formData.append("file", file);
  if (text) formData.append("text", text);
  formData.append("routing_mode", state.routingMode);
  formData.append("ignore_history", String(ignoreHistory));

  const resp = await fetch("/api/ingest/whatsapp", { method: "POST", body: formData });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.detail || `Import failed (${resp.status})`);

  await syncState({ renderChat: true });
  renderRecentIngestBatches();
  return data;
}

document.getElementById("importChatBtn").onclick = openIngestModal;
document.getElementById("closeIngestBtn").onclick = () => Motion.closeOverlay(ingestBackdrop, ingestModal);
document.getElementById("cancelIngestBtn").onclick = () => Motion.closeOverlay(ingestBackdrop, ingestModal);
ingestBackdrop.onclick = (e) => {
  if (e.target === ingestBackdrop) Motion.closeOverlay(ingestBackdrop, ingestModal);
};
document.getElementById("clearIngestFileBtn").onclick = (e) => {
  e.stopPropagation();
  setIngestFile(null);
};

ingestDropZone.onclick = () => ingestFileInput.click();
ingestDropZone.onkeydown = (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    ingestFileInput.click();
  }
};
ingestFileInput.onchange = () => {
  if (ingestFileInput.files?.[0]) setIngestFile(ingestFileInput.files[0]);
};

ingestDropZone.addEventListener("dragover", (e) => {
  e.preventDefault();
  ingestDropZone.classList.add("drag-over");
});
ingestDropZone.addEventListener("dragleave", () => ingestDropZone.classList.remove("drag-over"));
ingestDropZone.addEventListener("drop", (e) => {
  e.preventDefault();
  ingestDropZone.classList.remove("drag-over");
  const dropped = e.dataTransfer?.files?.[0];
  if (dropped) setIngestFile(dropped);
});

ingestForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = ingestTextInput.value.trim();
  if (!selectedIngestFile && !text) {
    ingestFeedback.textContent = "Drop a .zip / .txt WhatsApp export or paste chat text first.";
    ingestFeedback.className = "ingest-feedback err";
    return;
  }

  ingestSubmitBtn.disabled = true;
  ingestSubmitBtn.textContent = "Extracting...";
  ingestFeedback.className = "ingest-feedback";
  ingestFeedback.textContent = "Checking message fingerprints and extracting items...";

  try {
    const res = await runWhatsAppIngest({
      file: selectedIngestFile,
      text,
      ignoreHistory: !ingestDedupCheck.checked,
    });
    ingestFeedback.textContent = res.reply;
    ingestFeedback.className = "ingest-feedback ok";
    setIngestFile(null);
    ingestTextInput.value = "";
  } catch (err) {
    ingestFeedback.textContent = err.message || "Import failed.";
    ingestFeedback.className = "ingest-feedback err";
  } finally {
    ingestSubmitBtn.disabled = false;
    ingestSubmitBtn.textContent = "Extract Items";
  }
});

// Direct drag-and-drop onto Copilot pane for .zip/.txt WhatsApp exports
copilotPane.addEventListener("dragover", (e) => {
  if (e.dataTransfer?.types?.includes("Files")) {
    e.preventDefault();
    copilotPane.classList.add("drag-over");
  }
});
copilotPane.addEventListener("dragleave", () => copilotPane.classList.remove("drag-over"));
copilotPane.addEventListener("drop", async (e) => {
  const dropped = e.dataTransfer?.files?.[0];
  if (!dropped) return;
  e.preventDefault();
  copilotPane.classList.remove("drag-over");
  try {
    await runWhatsAppIngest({ file: dropped, ignoreHistory: false });
  } catch (err) {
    appendCopilotMessage("assistant", `Import failed: ${err.message}`, [], { route: "local", bytes_sent: 0 });
  }
});

document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    if (cmdBackdrop.classList.contains("hidden")) openCmdBar();
    else Motion.closeOverlay(cmdBackdrop, cmdModal);
  } else if (e.key === "Escape") {
    if (!cmdBackdrop.classList.contains("hidden")) Motion.closeOverlay(cmdBackdrop, cmdModal);
    else if (!ingestBackdrop.classList.contains("hidden")) Motion.closeOverlay(ingestBackdrop, ingestModal);
    else if (!itemModalBackdrop.classList.contains("hidden")) Motion.closeOverlay(itemModalBackdrop, itemModal);
    else if (state.traceOpen) traceToggleBtn.click();
  }
});

// Live Reminder Alerts + Sound + Browser Notifications
function saveAlertedKey(key) {
  state.dismissedAlerts[key] = true;
  localStorage.setItem("relay_dismissed_alerts", JSON.stringify(state.dismissedAlerts));
}

function removeAlertToast(remId) {
  alertToastContainer.querySelectorAll(`[data-rem-id="${remId}"]`).forEach((el) => el.remove());
}

function showDueReminderToast(rem) {
  const key = `${rem.id}:${rem.remind_at}`;
  if (state.dismissedAlerts[key] || alertToastContainer.querySelector(`[data-alert-key="${CSS.escape(key)}"]`)) {
    return;
  }

  playSoftChime();
  if ("Notification" in window && Notification.permission === "granted") {
    try {
      new Notification("Relay Reminder Due", { body: rem.message });
    } catch {
      // Notification API blocked or unsupported in frame
    }
  }

  const toast = document.createElement("div");
  toast.className = "alert-toast";
  toast.dataset.remId = String(rem.id);
  toast.dataset.alertKey = key;
  toast.innerHTML = `
    <div class="alert-toast-title">Reminder Due · ${escapeHtml(formatRelativeDate(rem.remind_at))}</div>
    <div class="alert-toast-msg">${escapeHtml(rem.message)}</div>
    <div class="alert-toast-actions">
      <button type="button" class="undo-inline js-done">Done ✓</button>
      <button type="button" class="undo-inline js-snooze">Snooze 10m</button>
      <button type="button" class="btn-text js-dismiss">Dismiss</button>
    </div>
  `;
  toast.querySelector(".js-done").onclick = async () => {
    saveAlertedKey(key);
    await completeReminder(rem.id);
  };
  toast.querySelector(".js-snooze").onclick = async () => {
    saveAlertedKey(key);
    await snoozeReminder(rem.id, 10);
  };
  toast.querySelector(".js-dismiss").onclick = () => {
    saveAlertedKey(key);
    toast.remove();
  };
  alertToastContainer.appendChild(toast);
  Motion.fadeIn(toast, 8);
}

function checkDueReminderAlerts() {
  const nowMs = Date.now();
  for (const rem of state.data.reminders || []) {
    if (rem.is_done) continue;
    const dueMs = new Date(rem.remind_at).getTime();
    if (!Number.isNaN(dueMs) && dueMs <= nowMs) {
      showDueReminderToast(rem);
    }
  }
}

function updateAlertsBtnLabel() {
  if (!("Notification" in window)) {
    alertsPermBtn.textContent = "🔔 In-App On";
    return;
  }
  if (Notification.permission === "granted") {
    alertsPermBtn.textContent = "🔔 Alerts On";
    alertsPermBtn.classList.add("active");
  } else {
    alertsPermBtn.textContent = "🔔 Alerts";
  }
}

alertsPermBtn.onclick = async () => {
  if ("Notification" in window && Notification.permission !== "granted") {
    await Notification.requestPermission();
  }
  updateAlertsBtnLabel();
  playSoftChime();
};

focusPauseBtn.onclick = () => {
  state.focus.running = !state.focus.running;
  updateFocusDisplay();
};
document.getElementById("focusStopBtn").onclick = () => {
  stopFocusInterval();
  state.focus.taskId = null;
  updateFocusDisplay();
};
document.getElementById("focusCompleteBtn").onclick = async () => {
  const tid = state.focus.taskId;
  stopFocusInterval();
  state.focus.taskId = null;
  updateFocusDisplay();
  if (tid) await toggleTask(tid, "done");
};

document.getElementById("xraySampleBtn").onclick = () => {
  xrayInput.value = "Summarize plan for alice@example.com or call 415-555-0192";
  xrayForm.dispatchEvent(new Event("submit"));
};
xrayForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const prompt = xrayInput.value.trim();
  if (!prompt) return;
  const res = await api("/api/privacy/xray", {
    method: "POST",
    body: JSON.stringify({ prompt, routing_mode: state.routingMode }),
  });
  renderXRayResult(res);
});

retrySyncBtn.onclick = () => syncState({ renderChat: true });

window.addEventListener("online", () => syncState());
window.addEventListener("offline", () => {
  state.isOffline = true;
  updateOfflineBanner();
  updateSidebarCounts();
});

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  deferredInstallPrompt = e;
  installAppBtn.classList.remove("hidden");
});

installAppBtn.onclick = async () => {
  if (!deferredInstallPrompt) return;
  deferredInstallPrompt.prompt();
  await deferredInstallPrompt.userChoice;
  deferredInstallPrompt = null;
  installAppBtn.classList.add("hidden");
};

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  });
}

(async function init() {
  applyTheme(state.theme);
  setCopilotOpen(state.copilotOpen);
  updateAlertsBtnLabel();
  await syncState({ renderChat: true });
  checkDueReminderAlerts();
  setInterval(() => syncState(), 20000);
  setInterval(checkDueReminderAlerts, 5000);
})();
