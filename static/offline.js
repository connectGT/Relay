(function (global) {
  const DB_NAME = "relay_offline_db";
  const DB_VERSION = 1;
  const SNAPSHOT_KEY = "workspace_snapshot";
  const FALLBACK_SNAPSHOT_KEY = "relay_offline_snapshot_v1";
  const FALLBACK_OUTBOX_KEY = "relay_offline_outbox_v1";

  let dbPromise = null;

  function openDb() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve) => {
      if (typeof indexedDB === "undefined") {
        resolve(null);
        return;
      }
      try {
        const req = indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains("kv")) {
            db.createObjectStore("kv");
          }
          if (!db.objectStoreNames.contains("outbox")) {
            db.createObjectStore("outbox", { keyPath: "opId", autoIncrement: true });
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
    return dbPromise;
  }

  function localIso(dt = new Date()) {
    const pad = (n) => String(n).padStart(2, "0");
    return (
      `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}` +
      `T${pad(dt.getHours())}:${pad(dt.getMinutes())}:${pad(dt.getSeconds())}`
    );
  }

  function nextOccurrenceIso(remindAt, recurrence) {
    const now = new Date();
    now.setMilliseconds(0);
    let base = new Date(remindAt);
    if (Number.isNaN(base.getTime())) base = new Date(now);
    const step = recurrence === "weekly" ? 7 : 1;

    const advanceOnce = (d) => {
      d.setDate(d.getDate() + step);
      if (recurrence === "weekdays") {
        while (d.getDay() === 0 || d.getDay() === 6) {
          d.setDate(d.getDate() + 1);
        }
      }
    };

    advanceOnce(base);
    while (base.getTime() <= now.getTime()) {
      advanceOnce(base);
    }
    return localIso(base);
  }

  async function getSnapshot() {
    const db = await openDb();
    if (!db) {
      try {
        return JSON.parse(localStorage.getItem(FALLBACK_SNAPSHOT_KEY) || "null");
      } catch {
        return null;
      }
    }
    return new Promise((resolve) => {
      const tx = db.transaction("kv", "readonly");
      const req = tx.objectStore("kv").get(SNAPSHOT_KEY);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => resolve(null);
    });
  }

  async function saveSnapshot(snapshot) {
    const copy = { ...snapshot, _cachedAt: localIso() };
    const db = await openDb();
    if (!db) {
      try {
        localStorage.setItem(FALLBACK_SNAPSHOT_KEY, JSON.stringify(copy));
      } catch {
        // Ignore quota errors
      }
      return;
    }
    return new Promise((resolve) => {
      const tx = db.transaction("kv", "readwrite");
      tx.objectStore("kv").put(copy, SNAPSHOT_KEY);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  }

  async function getOutbox() {
    const db = await openDb();
    if (!db) {
      try {
        return JSON.parse(localStorage.getItem(FALLBACK_OUTBOX_KEY) || "[]");
      } catch {
        return [];
      }
    }
    return new Promise((resolve) => {
      const tx = db.transaction("outbox", "readonly");
      const req = tx.objectStore("outbox").getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => resolve([]);
    });
  }

  async function saveOutboxList(ops) {
    const db = await openDb();
    if (!db) {
      localStorage.setItem(FALLBACK_OUTBOX_KEY, JSON.stringify(ops));
      return;
    }
    return new Promise((resolve) => {
      const tx = db.transaction("outbox", "readwrite");
      const store = tx.objectStore("outbox");
      store.clear();
      for (const op of ops) {
        const clean = { ...op };
        delete clean.opId;
        store.add(clean);
      }
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  }

  async function enqueueOp(op) {
    const db = await openDb();
    if (!db) {
      const ops = await getOutbox();
      ops.push({ ...op, opId: Date.now() + Math.random() });
      localStorage.setItem(FALLBACK_OUTBOX_KEY, JSON.stringify(ops));
      return;
    }
    return new Promise((resolve) => {
      const tx = db.transaction("outbox", "readwrite");
      tx.objectStore("outbox").add({ ...op, queuedAt: localIso() });
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  }

  async function deleteOp(opId) {
    const db = await openDb();
    if (!db) {
      const ops = (await getOutbox()).filter((o) => o.opId !== opId);
      localStorage.setItem(FALLBACK_OUTBOX_KEY, JSON.stringify(ops));
      return;
    }
    return new Promise((resolve) => {
      const tx = db.transaction("outbox", "readwrite");
      tx.objectStore("outbox").delete(opId);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  }

  function refreshDerivedFields(snapshot) {
    const nowStr = localIso();
    snapshot.reminders = (snapshot.reminders || []).map((r) => ({
      ...r,
      is_overdue: !r.is_done && String(r.remind_at || "") <= nowStr,
    }));
    snapshot.reminders.sort((a, b) => {
      if (Boolean(a.is_done) !== Boolean(b.is_done)) return a.is_done ? 1 : -1;
      return String(a.remind_at).localeCompare(String(b.remind_at));
    });

    const openTasks = (snapshot.tasks || []).filter((t) => t.status !== "done");
    const activeRems = (snapshot.reminders || []).filter((r) => !r.is_done);
    const overdue = activeRems.filter((r) => r.is_overdue);
    snapshot.brief = {
      ...(snapshot.brief || { collisions: [], schedule_blocks: [] }),
      overdue_count: overdue.length,
      upcoming_count: activeRems.length - overdue.length,
      open_task_count: openTasks.length,
    };
    return snapshot;
  }

  function makeTempId() {
    return -Math.floor(Date.now() + Math.random() * 999);
  }

  function pushOfflineAudit(snapshot, entityType, entityId, action, summary) {
    snapshot.audit = [
      {
        id: makeTempId(),
        entity_type: entityType,
        entity_id: entityId,
        action,
        summary: `${summary} (Queued offline)`,
        undone: false,
        created_at: localIso(),
      },
      ...(snapshot.audit || []),
    ];
  }

  async function applyOfflineMutation(baseSnapshot, method, path, body) {
    const snapshot = structuredClone(
      baseSnapshot || {
        health: { status: "offline", app: "Relay", routing_mode: "local", local_provider: "pwa-offline", local_model: "indexeddb-cache" },
        tasks: [],
        reminders: [],
        notes: [],
        audit: [],
        traces: [],
        ingest_batches: [],
        brief: { overdue_count: 0, upcoming_count: 0, open_task_count: 0, collisions: [], schedule_blocks: [] },
        history: [],
      }
    );
    const upperMethod = String(method || "GET").toUpperCase();
    const cleanPath = String(path).split("?")[0];
    const nowStr = localIso();
    let outbox = await getOutbox();
    let responsePayload = {};

    // Tasks
    if (upperMethod === "POST" && cleanPath === "/api/tasks") {
      const tempId = makeTempId();
      const task = {
        id: tempId,
        title: String(body.title || "").trim(),
        priority: String(body.priority || "medium").toLowerCase(),
        status: "todo",
        due_at: body.due_at || null,
        created_at: nowStr,
        updated_at: nowStr,
        related_notes: [],
        _offline_pending: true,
      };
      snapshot.tasks = [task, ...(snapshot.tasks || [])];
      await enqueueOp({ kind: "create_task", tempId, body });
      pushOfflineAudit(snapshot, "task", tempId, "create", `Created task '${task.title}'`);
      responsePayload = { task, offline: true };
    } else if (upperMethod === "PATCH" && cleanPath.startsWith("/api/tasks/")) {
      const id = Number(cleanPath.split("/").pop());
      const task = (snapshot.tasks || []).find((t) => Number(t.id) === id);
      if (task) {
        if (body.title !== undefined) task.title = String(body.title).trim();
        if (body.priority !== undefined) task.priority = String(body.priority).toLowerCase();
        if (body.status !== undefined) task.status = String(body.status).toLowerCase();
        if (body.due_at !== undefined) task.due_at = body.due_at || null;
        task.updated_at = nowStr;
        task._offline_pending = true;
      }
      await enqueueOp({ kind: "patch_task", id, body });
      pushOfflineAudit(snapshot, "task", id, "update", `Updated task '${task?.title || id}'`);
      responsePayload = { task, offline: true };
    } else if (upperMethod === "DELETE" && cleanPath.startsWith("/api/tasks/")) {
      const id = Number(cleanPath.split("/").pop());
      const task = (snapshot.tasks || []).find((t) => Number(t.id) === id);
      snapshot.tasks = (snapshot.tasks || []).filter((t) => Number(t.id) !== id);
      if (id < 0) {
        outbox = outbox.filter((op) => !(Number(op.tempId) === id || Number(op.id) === id));
        await saveOutboxList(outbox);
      } else {
        await enqueueOp({ kind: "delete_task", id });
      }
      pushOfflineAudit(snapshot, "task", id, "delete", `Deleted task '${task?.title || id}'`);
      responsePayload = { deleted: id, offline: true };
    }

    // Reminders
    else if (upperMethod === "POST" && cleanPath === "/api/reminders") {
      const tempId = makeTempId();
      const remindAt = String(body.remind_at || nowStr).slice(0, 19);
      const rem = {
        id: tempId,
        message: String(body.message || "").trim(),
        remind_at: remindAt.length === 16 ? `${remindAt}:00` : remindAt,
        recurrence: String(body.recurrence || "none").toLowerCase(),
        is_done: false,
        is_overdue: false,
        created_at: nowStr,
        _offline_pending: true,
      };
      snapshot.reminders = [...(snapshot.reminders || []), rem];
      await enqueueOp({ kind: "create_reminder", tempId, body: { ...body, remind_at: rem.remind_at } });
      pushOfflineAudit(snapshot, "reminder", tempId, "create", `Scheduled reminder '${rem.message}'`);
      responsePayload = { reminder: rem, offline: true };
    } else if (upperMethod === "PATCH" && cleanPath.startsWith("/api/reminders/")) {
      const id = Number(cleanPath.split("/").pop());
      const rem = (snapshot.reminders || []).find((r) => Number(r.id) === id);
      if (rem) {
        if (body.message !== undefined) rem.message = String(body.message).trim();
        if (body.remind_at !== undefined) {
          const val = String(body.remind_at).slice(0, 19);
          rem.remind_at = val.length === 16 ? `${val}:00` : val;
        }
        if (body.recurrence !== undefined) rem.recurrence = String(body.recurrence).toLowerCase();
        rem._offline_pending = true;
      }
      await enqueueOp({ kind: "patch_reminder", id, body });
      pushOfflineAudit(snapshot, "reminder", id, "update", `Updated reminder '${rem?.message || id}'`);
      responsePayload = { reminder: rem, offline: true };
    } else if (upperMethod === "POST" && /^\/api\/reminders\/-?\d+\/complete$/.test(cleanPath)) {
      const parts = cleanPath.split("/");
      const id = Number(parts[3]);
      const rem = (snapshot.reminders || []).find((r) => Number(r.id) === id);
      if (rem) {
        const rec = rem.recurrence || "none";
        if (rec !== "none") {
          rem.remind_at = nextOccurrenceIso(rem.remind_at, rec);
          rem.is_done = false;
        } else {
          rem.is_done = true;
        }
        rem._offline_pending = true;
      }
      await enqueueOp({ kind: "complete_reminder", id });
      pushOfflineAudit(snapshot, "reminder", id, "complete", `Completed reminder '${rem?.message || id}'`);
      responsePayload = { reminder: rem, offline: true };
    } else if (upperMethod === "POST" && /^\/api\/reminders\/-?\d+\/snooze$/.test(cleanPath)) {
      const parts = cleanPath.split("/");
      const id = Number(parts[3]);
      const mins = Math.max(1, Number(body?.minutes || 10));
      const rem = (snapshot.reminders || []).find((r) => Number(r.id) === id);
      if (rem) {
        const cur = new Date(rem.remind_at);
        const now = new Date();
        const base = Number.isNaN(cur.getTime()) ? now : cur > now ? cur : now;
        base.setMinutes(base.getMinutes() + mins);
        base.setSeconds(0, 0);
        rem.remind_at = localIso(base);
        rem.is_done = false;
        rem._offline_pending = true;
      }
      await enqueueOp({ kind: "snooze_reminder", id, body: { minutes: mins } });
      pushOfflineAudit(snapshot, "reminder", id, "snooze", `Snoozed reminder '${rem?.message || id}' (+${mins}m)`);
      responsePayload = { reminder: rem, offline: true };
    } else if (upperMethod === "DELETE" && cleanPath.startsWith("/api/reminders/")) {
      const id = Number(cleanPath.split("/").pop());
      const rem = (snapshot.reminders || []).find((r) => Number(r.id) === id);
      snapshot.reminders = (snapshot.reminders || []).filter((r) => Number(r.id) !== id);
      if (id < 0) {
        outbox = outbox.filter((op) => !(Number(op.tempId) === id || Number(op.id) === id));
        await saveOutboxList(outbox);
      } else {
        await enqueueOp({ kind: "delete_reminder", id });
      }
      pushOfflineAudit(snapshot, "reminder", id, "delete", `Deleted reminder '${rem?.message || id}'`);
      responsePayload = { deleted: id, offline: true };
    }

    // Notes
    else if (upperMethod === "POST" && cleanPath === "/api/notes") {
      const tempId = makeTempId();
      const note = {
        id: tempId,
        title: String(body.title || "").trim(),
        content: String(body.content || "").trim(),
        tags: Array.isArray(body.tags) ? body.tags : [],
        created_at: nowStr,
        updated_at: nowStr,
        _offline_pending: true,
      };
      snapshot.notes = [note, ...(snapshot.notes || [])];
      await enqueueOp({ kind: "create_note", tempId, body });
      pushOfflineAudit(snapshot, "note", tempId, "create", `Saved note '${note.title}'`);
      responsePayload = { note, offline: true };
    } else if (upperMethod === "PATCH" && cleanPath.startsWith("/api/notes/")) {
      const id = Number(cleanPath.split("/").pop());
      const note = (snapshot.notes || []).find((n) => Number(n.id) === id);
      if (note) {
        if (body.title !== undefined) note.title = String(body.title).trim();
        if (body.content !== undefined) note.content = String(body.content).trim();
        if (body.tags !== undefined) note.tags = Array.isArray(body.tags) ? body.tags : [];
        note.updated_at = nowStr;
        note._offline_pending = true;
      }
      await enqueueOp({ kind: "patch_note", id, body });
      pushOfflineAudit(snapshot, "note", id, "update", `Updated note '${note?.title || id}'`);
      responsePayload = { note, offline: true };
    } else if (upperMethod === "DELETE" && cleanPath.startsWith("/api/notes/")) {
      const id = Number(cleanPath.split("/").pop());
      const note = (snapshot.notes || []).find((n) => Number(n.id) === id);
      snapshot.notes = (snapshot.notes || []).filter((n) => Number(n.id) !== id);
      if (id < 0) {
        outbox = outbox.filter((op) => !(Number(op.tempId) === id || Number(op.id) === id));
        await saveOutboxList(outbox);
      } else {
        await enqueueOp({ kind: "delete_note", id });
      }
      pushOfflineAudit(snapshot, "note", id, "delete", `Deleted note '${note?.title || id}'`);
      responsePayload = { deleted: id, offline: true };
    } else {
      throw new Error("This action requires a live connection to your Relay server.");
    }

    refreshDerivedFields(snapshot);
    await saveSnapshot(snapshot);
    return { snapshot, response: responsePayload };
  }

  async function flushOutbox(fetchImpl = global.fetch.bind(global)) {
    const ops = await getOutbox();
    if (!ops.length) return { synced: 0, remaining: 0 };

    const idMap = new Map();
    let synced = 0;

    const resolveId = (rawId) => (idMap.has(Number(rawId)) ? idMap.get(Number(rawId)) : rawId);

    for (const op of ops) {
      let url = "";
      let method = "POST";
      let body = null;

      if (op.kind === "create_task") {
        url = "/api/tasks";
        method = "POST";
        body = op.body;
      } else if (op.kind === "patch_task") {
        url = `/api/tasks/${resolveId(op.id)}`;
        method = "PATCH";
        body = op.body;
      } else if (op.kind === "delete_task") {
        url = `/api/tasks/${resolveId(op.id)}`;
        method = "DELETE";
      } else if (op.kind === "create_reminder") {
        url = "/api/reminders";
        method = "POST";
        body = op.body;
      } else if (op.kind === "patch_reminder") {
        url = `/api/reminders/${resolveId(op.id)}`;
        method = "PATCH";
        body = op.body;
      } else if (op.kind === "complete_reminder") {
        url = `/api/reminders/${resolveId(op.id)}/complete`;
        method = "POST";
      } else if (op.kind === "snooze_reminder") {
        url = `/api/reminders/${resolveId(op.id)}/snooze`;
        method = "POST";
        body = op.body;
      } else if (op.kind === "delete_reminder") {
        url = `/api/reminders/${resolveId(op.id)}`;
        method = "DELETE";
      } else if (op.kind === "create_note") {
        url = "/api/notes";
        method = "POST";
        body = op.body;
      } else if (op.kind === "patch_note") {
        url = `/api/notes/${resolveId(op.id)}`;
        method = "PATCH";
        body = op.body;
      } else if (op.kind === "delete_note") {
        url = `/api/notes/${resolveId(op.id)}`;
        method = "DELETE";
      }

      try {
        const resp = await fetchImpl(url, {
          method,
          headers: body !== null ? { "Content-Type": "application/json" } : {},
          body: body !== null ? JSON.stringify(body) : undefined,
        });

        if (resp.status === 404) {
          await deleteOp(op.opId);
          continue;
        }
        if (!resp.ok) {
          break;
        }
        const data = await resp.json().catch(() => ({}));
        if (op.kind === "create_task" && data.task?.id) idMap.set(Number(op.tempId), data.task.id);
        if (op.kind === "create_reminder" && data.reminder?.id) idMap.set(Number(op.tempId), data.reminder.id);
        if (op.kind === "create_note" && data.note?.id) idMap.set(Number(op.tempId), data.note.id);
        await deleteOp(op.opId);
        synced += 1;
      } catch {
        break;
      }
    }

    const remaining = (await getOutbox()).length;
    return { synced, remaining };
  }

  async function handleOfflineCopilot(text, baseSnapshot) {
    const cleaned = text.trim();
    const lower = cleaned.toLowerCase();
    const meta = {
      route: "local",
      provider: "pwa-offline",
      model: "indexeddb-queue",
      reason: "Server offline — executed in local PWA cache and queued for sync",
      pii_count: 0,
      bytes_sent: 0,
      latency_ms: 1,
    };

    // Add task
    const taskMatch = cleaned.match(/^(?:add|create)\s+(?:a\s+)?(?:(high|medium|low)\s+priority\s+)?task\b[:\-]?\s*(.+)$/i);
    if (taskMatch) {
      const priority = (taskMatch[1] || "medium").toLowerCase();
      const title = taskMatch[2].trim();
      const { snapshot, response } = await applyOfflineMutation(baseSnapshot, "POST", "/api/tasks", { title, priority });
      return {
        snapshot,
        reply: `Queued offline: Created ${priority}-priority task "${response.task.title}". Will sync automatically when Relay reconnects.`,
        tool_events: [{ name: "create_task", label: "Queued task (offline)", arguments: { title, priority }, result: response, latency_ms: 1 }],
        meta,
      };
    }

    // Complete task
    const doneMatch = cleaned.match(/^(?:complete|finish|done)\s+task\s+(.+)$/i);
    if (doneMatch) {
      const target = doneMatch[1].trim().toLowerCase();
      const found = (baseSnapshot?.tasks || []).find((t) => t.status !== "done" && t.title.toLowerCase().includes(target));
      if (!found) {
        return { snapshot: baseSnapshot, reply: `No cached open task matching "${doneMatch[1].trim()}".`, tool_events: [], meta };
      }
      const { snapshot, response } = await applyOfflineMutation(baseSnapshot, "PATCH", `/api/tasks/${found.id}`, { status: "done" });
      return {
        snapshot,
        reply: `Queued offline: Marked "${found.title}" as done.`,
        tool_events: [{ name: "complete_task", label: "Completed task (offline)", arguments: { title: found.title }, result: response, latency_ms: 1 }],
        meta,
      };
    }

    // Save note
    const noteMatch = cleaned.match(/^(?:save|add|create)\s+(?:a\s+)?note\b[:\-]?\s*(.+)$/i);
    if (noteMatch) {
      const rawBody = noteMatch[1].trim();
      const sep = rawBody.indexOf(":");
      const title = sep > 0 ? rawBody.slice(0, sep).trim() : "Quick Note";
      const content = sep > 0 ? rawBody.slice(sep + 1).trim() : rawBody;
      const { snapshot, response } = await applyOfflineMutation(baseSnapshot, "POST", "/api/notes", { title, content, tags: [] });
      return {
        snapshot,
        reply: `Queued offline: Saved note "${response.note.title}".`,
        tool_events: [{ name: "save_note", label: "Queued note (offline)", arguments: { title, content }, result: response, latency_ms: 1 }],
        meta,
      };
    }

    // Create reminder ("remind me ... in X min/hours")
    const remMatch = cleaned.match(/^remind\s+me\s+(?:to\s+)?(.+?)\s+in\s+(\d+)\s*(min|minute|minutes|hour|hours)$/i);
    if (remMatch) {
      const msg = remMatch[1].trim();
      const amt = Number(remMatch[2]);
      const unit = remMatch[3].toLowerCase();
      const target = new Date(Date.now() + (unit.includes("hour") ? amt * 3600000 : amt * 60000));
      target.setSeconds(0, 0);
      const remindAt = localIso(target);
      const { snapshot, response } = await applyOfflineMutation(baseSnapshot, "POST", "/api/reminders", {
        message: msg,
        remind_at: remindAt,
        recurrence: "none",
      });
      return {
        snapshot,
        reply: `Queued offline: Reminder "${msg}" scheduled for ${remindAt}.`,
        tool_events: [{ name: "create_reminder", label: "Queued reminder (offline)", arguments: { message: msg, remind_at: remindAt }, result: response, latency_ms: 1 }],
        meta,
      };
    }

    // Cached reads
    if (lower.includes("list tasks") || lower.includes("show tasks") || lower.includes("my tasks")) {
      const open = (baseSnapshot?.tasks || []).filter((t) => t.status !== "done");
      const text = open.length ? open.map((t) => `• [${t.priority}] ${t.title}`).join("\n") : "No cached open tasks.";
      return { snapshot: baseSnapshot, reply: text, tool_events: [], meta };
    }
    if (lower.includes("list reminders") || lower.includes("show reminders") || lower.includes("my reminders")) {
      const active = (baseSnapshot?.reminders || []).filter((r) => !r.is_done);
      const text = active.length ? active.map((r) => `• ${r.message} (${r.remind_at})`).join("\n") : "No cached active reminders.";
      return { snapshot: baseSnapshot, reply: text, tool_events: [], meta };
    }
    if (lower.includes("list notes") || lower.includes("show notes") || lower.includes("my notes")) {
      const notes = baseSnapshot?.notes || [];
      const text = notes.length ? notes.map((n) => `• ${n.title}`).join("\n") : "No cached notes.";
      return { snapshot: baseSnapshot, reply: text, tool_events: [], meta };
    }

    return {
      snapshot: baseSnapshot,
      reply:
        "Relay server is currently offline (laptop asleep/disconnected). You can still view cached notes/tasks/reminders, toggle tasks, snooze reminders, or run commands like:\n" +
        "• Add high priority task Review slides\n" +
        "• Remind me to test demo in 15 minutes\n" +
        "• Save note Idea: Add PWA offline cache\n" +
        "Full qwen2.5:7b reasoning & queued changes sync automatically once reconnected.",
      tool_events: [],
      meta,
    };
  }

  global.RelayOffline = {
    getSnapshot,
    saveSnapshot,
    getOutbox,
    applyOfflineMutation,
    flushOutbox,
    handleOfflineCopilot,
  };
})(window);
