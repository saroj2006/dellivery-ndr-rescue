const state = {
  conversations: [],
  selectedId: null,
  selectedConv: null,
  maskPii: false,
  brands: [],
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3200);
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtTime(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return iso;
  }
}

function fmtDuration(sec) {
  if (!sec || sec <= 0) return "0s";
  if (sec < 60) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${(sec / 60).toFixed(1)}m`;
  return `${(sec / 3600).toFixed(1)}h`;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `HTTP ${res.status}`);
  }
  return res.json();
}

function stateBadgeClass(st) {
  return `badge badge-${st || "default"}`;
}

function prettyReason(code) {
  return (code || "").replace(/_/g, " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
}

// ── Tabs ──────────────────────────────────────────────────────────────────────

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    const target = btn.dataset.tab;
    document.querySelectorAll(".tab").forEach((b) => {
      b.classList.toggle("active", b === btn);
      b.setAttribute("aria-selected", String(b === btn));
    });
    $("view-ops").classList.toggle("active", target === "ops");
    $("view-chat").classList.toggle("active", target === "chat");
    $("view-tools").classList.toggle("active", target === "tools");
    $("view-brands").classList.toggle("active", target === "brands");
    if (target === "chat" && state.selectedId) {
      $("wa-conv-select").value = state.selectedId;
      renderWhatsAppView();
    } else if (target === "tools") {
      loadEvalReport();
      loadVoiceCalls();
    } else if (target === "brands") {
      renderBrandConfigs();
    }
  });
});

// ── Health, Brands, Metrics ───────────────────────────────────────────────────

async function loadHealth() {
  const h = await api("/health");
  const pill = $("tms-pill");
  if (h.tms_connected) {
    pill.textContent = "TMS: Connected";
    pill.className = "pill pill-ok";
    $("btn-sync-tms").disabled = false;
  } else {
    pill.textContent = "TMS: Demo Mode";
    pill.className = "pill pill-muted";
    $("btn-sync-tms").disabled = true;
  }
}

async function loadBrands() {
  const data = await api("/api/brands");
  state.brands = data.brands || [];
  const filterSel = $("f-brand");
  const modalSel = $("n-brand");
  filterSel.innerHTML = `<option value="">All brands</option>`;
  modalSel.innerHTML = "";
  for (const b of state.brands) {
    filterSel.insertAdjacentHTML("beforeend", `<option value="${esc(b.brand)}">${esc(b.brand)}</option>`);
    modalSel.insertAdjacentHTML("beforeend", `<option value="${esc(b.brand)}">${esc(b.brand)}</option>`);
  }
}

async function loadMetrics() {
  const m = await api("/api/metrics");
  $("m-contacted").textContent = m.contacted;
  $("m-rescued-pct").textContent = `${m.rescued_pct}%`;
  $("m-rescued-count").textContent = `${m.rescued} saved from RTO`;
  $("m-resolved").textContent = m.resolved;
  $("m-rto").textContent = `${m.rto} RTO confirmed`;
  $("m-attention").textContent = m.escalated + m.opted_out + m.abusive_closed;
  $("m-attention-sub").textContent = `${m.escalated} escalated · ${m.opted_out} opt-out`;
  $("m-ttr").textContent = fmtDuration(m.median_time_to_resolve_sec);
  $("m-cost").textContent = `₹${Number(m.cost_per_rescued_inr || 0).toFixed(2)}`;
  $("m-savings").textContent = `Target < ₹10 · ₹${(m.estimated_rto_savings_inr || 0).toLocaleString("en-IN")} saved`;
}

// ── Queue & Filters ───────────────────────────────────────────────────────────

async function loadQueue() {
  const params = new URLSearchParams();
  if ($("f-state").value) params.set("state", $("f-state").value);
  if ($("f-lang").value) params.set("language", $("f-lang").value);
  if ($("f-reason").value) params.set("reason_code", $("f-reason").value);
  if ($("f-brand").value) params.set("brand", $("f-brand").value);
  if ($("f-search").value.trim()) params.set("search", $("f-search").value.trim());

  const data = await api(`/api/conversations?${params.toString()}`);
  state.conversations = data.items || [];
  $("queue-count").textContent = state.conversations.length;

  const list = $("queue-list");
  if (!state.conversations.length) {
    list.innerHTML = `<div class="empty-state">No matching conversations. Try clearing filters or click <strong>Seed Demo</strong>.</div>`;
  } else {
    list.innerHTML = state.conversations
      .map((c) => {
        const sel = c.conversation_id === state.selectedId ? "selected" : "";
        return `
          <button class="queue-item ${sel}" data-cid="${esc(c.conversation_id)}">
            <div class="qi-top">
              <span class="qi-awb">${esc(c.awb)}</span>
              <span class="${stateBadgeClass(c.state)}">${esc(c.state.replace(/_/g, " "))}</span>
            </div>
            <div class="qi-sub">
              <span>${esc(c.brand || "Dellivery")} · ${esc(c.city || "—")}</span>
              <span>${esc((c.language || "en").toUpperCase())}</span>
            </div>
            <div class="qi-preview">${esc(c.last_message_preview || prettyReason(c.reason_code))}</div>
          </button>
        `;
      })
      .join("");
    list.querySelectorAll(".queue-item").forEach((el) => {
      el.addEventListener("click", () => selectConversation(el.dataset.cid));
    });
  }

  // Keep WhatsApp simulator dropdown in sync
  const waSel = $("wa-conv-select");
  const prev = waSel.value;
  waSel.innerHTML = `<option value="">— Select conversation —</option>`;
  for (const c of state.conversations) {
    const lbl = `${c.awb} · ${c.brand || ""} (${prettyReason(c.reason_code)}, ${(c.language || "en").toUpperCase()})`;
    waSel.insertAdjacentHTML("beforeend", `<option value="${esc(c.conversation_id)}">${esc(lbl)}</option>`);
  }
  if (state.selectedId && state.conversations.some((c) => c.conversation_id === state.selectedId)) {
    waSel.value = state.selectedId;
  } else if (prev) {
    waSel.value = prev;
  }
}

async function selectConversation(cid) {
  state.selectedId = cid;
  if (!cid) return;
  const conv = await api(`/api/conversations/${cid}`);
  state.selectedConv = conv;
  renderOpsConversation();
  renderWhatsAppView();
  await loadTimeline(conv.awb);
  document.querySelectorAll(".queue-item").forEach((el) => {
    el.classList.toggle("selected", el.dataset.cid === cid);
  });
}

function renderOpsConversation() {
  const conv = state.selectedConv;
  if (!conv) {
    $("conv-empty").classList.remove("hidden");
    $("conv-active").classList.add("hidden");
    return;
  }
  $("conv-empty").classList.add("hidden");
  $("conv-active").classList.remove("hidden");

  $("c-awb").textContent = conv.awb;
  const sb = $("c-state-badge");
  sb.textContent = conv.state.replace(/_/g, " ");
  sb.className = stateBadgeClass(conv.state);
  $("c-lang-badge").textContent = (conv.language || "en").toUpperCase();
  $("c-meta").textContent =
    `${conv.brand || "Dellivery"} · ${prettyReason(conv.reason_code)} · ${conv.city || "—"} · COD ₹${Math.round(conv.cod_amount || 0)}` +
    (conv.outcome_action ? ` · Outcome: ${conv.outcome_action}` : "");

  const isTakeover = Boolean(conv.human_takeover);
  const tb = $("btn-takeover");
  tb.textContent = isTakeover ? "Resume AI" : "Take Over";
  tb.className = isTakeover ? "btn btn-primary btn-sm" : "btn btn-warn btn-sm";
  $("takeover-hint").innerHTML = isTakeover
    ? `<strong>Human takeover active</strong> (${esc(conv.assigned_agent || "Ops")}) — AI auto-replies paused.`
    : `AI is active. Click <strong>Take Over</strong> to pause AI auto-replies.`;

  const stream = $("ops-messages");
  stream.innerHTML = (conv.messages || [])
    .map((m) => {
      const content = state.maskPii ? m.masked_text : m.text;
      const who =
        m.sender === "customer"
          ? "Customer"
          : m.sender === "human_ops"
          ? `Ops · ${m.metadata?.agent || "Agent"}`
          : m.sender === "system"
          ? "System"
          : "AI Agent";
      const act = m.metadata?.detected_action ? ` · ${m.metadata.detected_action}` : "";
      return `
        <div class="msg msg-${esc(m.sender)}">
          <div>${esc(content)}</div>
          <div class="msg-meta">
            <span>${esc(who)}${esc(act)}</span>
            <span>${esc(fmtTime(m.created_at))}</span>
          </div>
        </div>
      `;
    })
    .join("");
  stream.scrollTop = stream.scrollHeight;
}

function renderWhatsAppView() {
  const conv = state.selectedConv;
  const container = $("wa-messages");
  if (!conv) {
    container.innerHTML = `<div class="wa-system-pill">Select a conversation on the left to start chatting in English, Hinglish, Hindi, or Tamil.</div>`;
    $("wa-lang-tag").textContent = "—";
    $("wa-status").textContent = "Official NDR Rescue Bot · online";
    return;
  }
  $("wa-lang-tag").textContent = (conv.language || "en").toUpperCase();
  $("wa-status").textContent = conv.human_takeover
    ? `Connected to ${conv.assigned_agent || "Gurugram Ops"}`
    : conv.state === "opted_out"
    ? "Opted out · no further messages"
    : `${conv.brand || "Dellivery"} · ${conv.awb}`;

  container.innerHTML = (conv.messages || [])
    .map((m) => {
      if (m.sender === "system") {
        return `<div class="wa-system-pill">${esc(m.text)}</div>`;
      }
      const cls = m.sender === "customer" ? "wa-out" : m.sender === "human_ops" ? "wa-ops" : "wa-in";
      const prefix = m.sender === "human_ops" ? `<strong>${esc(m.metadata?.agent || "Ops")}:</strong> ` : "";
      const ticks = m.sender === "customer" ? " ✓✓" : "";
      return `
        <div class="wa-bubble ${cls}">
          <div>${prefix}${esc(m.text)}</div>
          <div class="wa-time">${esc(fmtTime(m.created_at))}${ticks}</div>
        </div>
      `;
    })
    .join("");
  container.scrollTop = container.scrollHeight;
}

async function loadTimeline(awb) {
  const data = await api(`/api/shipments/${encodeURIComponent(awb)}/timeline`);
  const items = data.timeline || [];
  $("timeline-count").textContent = items.length;
  const list = $("timeline-list");
  if (!items.length) {
    list.innerHTML = `<div class="empty-state">No events recorded yet.</div>`;
    return;
  }
  list.innerHTML = items
    .map((ev) => {
      let cls = "";
      if (ev.event_type.includes("SUCCEEDED")) cls = "tl-ok";
      else if (ev.event_type.includes("FAILED") || ev.event_type.includes("OPT_OUT") || ev.event_type.includes("ABUSIVE")) cls = "tl-danger";
      else if (ev.event_type.includes("REMINDER") || ev.event_type.includes("ESCALATED") || ev.event_type.includes("TAKEOVER")) cls = "tl-warn";

      const p = ev.payload || {};
      const tags = [];
      if (p.idempotency_key) tags.push(`key: ${p.idempotency_key}`);
      if (p.replayed) tags.push("idempotent replay");
      if (p.recovered) tags.push("recovered lost resp");
      if (p.demo_mode) tags.push("local demo");

      return `
        <div class="tl-item ${cls}">
          <div class="tl-type">${esc(ev.event_type)}</div>
          <div class="tl-detail">${esc(ev.detail)}</div>
          ${tags.length ? `<div class="tl-tags">${tags.map((t) => `<span class="tl-tag">${esc(t)}</span>`).join("")}</div>` : ""}
          <div class="tl-time">${esc(fmtTime(ev.created_at))}</div>
        </div>
      `;
    })
    .join("");
}

async function refreshAll() {
  await Promise.all([loadHealth(), loadMetrics(), loadQueue()]);
  if (state.selectedId) {
    await selectConversation(state.selectedId);
  }
}

// ── Wire interactions ─────────────────────────────────────────────────────────

["f-state", "f-lang", "f-reason", "f-brand"].forEach((id) => {
  $(id).addEventListener("change", loadQueue);
});
let searchTimer;
$("f-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadQueue, 200);
});

$("toggle-mask").addEventListener("change", (e) => {
  state.maskPii = e.target.checked;
  renderOpsConversation();
});

$("btn-open-in-wa").addEventListener("click", () => {
  document.querySelector('.tab[data-tab="chat"]').click();
});

$("btn-takeover").addEventListener("click", async () => {
  if (!state.selectedConv) return;
  const enable = !state.selectedConv.human_takeover;
  const agent = $("ops-agent-name").value.trim() || "Gurugram Ops";
  await api(`/api/conversations/${state.selectedId}/takeover`, {
    method: "POST",
    body: JSON.stringify({ enabled: enable, agent_name: agent }),
  });
  showToast(enable ? `Human takeover enabled (${agent})` : "AI agent resumed");
  await refreshAll();
});

$("btn-remind").addEventListener("click", async () => {
  if (!state.selectedConv) return;
  const res = await api(`/api/conversations/${state.selectedId}/remind`, { method: "POST" });
  showToast(
    res.status === "reminded"
      ? "Single reminder sent (max 1 enforced)"
      : res.status === "escalated"
      ? "Escalated to Gurugram Ops & queued outbound voice call"
      : `No reminder sent (state: ${res.status})`
  );
  await refreshAll();
  loadVoiceCalls();
});

$("btn-voice-call").addEventListener("click", async () => {
  if (!state.selectedConv) return;
  const call = await api(`/api/conversations/${state.selectedId}/voice-call`, { method: "POST" });
  showToast(`Queued outbound voice call (${call.call_id})`);
  await refreshAll();
  loadVoiceCalls();
});

// ── Eval Report, Pincode Checker & Voice Queue (Day 4) ────────────────────────

function parseBarPct(str) {
  const m = String(str || "").match(/\(([\d.]+)%\)/);
  return m ? Number(m[1]) : 0;
}

async function loadEvalReport() {
  try {
    const r = await api("/api/eval/report");
    $("eval-badge").textContent = `${r.passed}/${r.total} passed`;
    $("ev-acc").textContent = `${r.accuracy_pct}%`;
    $("ev-rescued").textContent = r.rescued;
    $("ev-cost").textContent = `₹${Number(r.cost_per_rescued_inr).toFixed(2)}`;
    $("ev-viol").textContent = r.promise_violations;

    $("ev-langs").innerHTML = Object.entries(r.by_language || {})
      .map(([k, v]) => {
        const pct = parseBarPct(v);
        return `<div class="bar-row"><span class="bar-label">${esc(k.toUpperCase())}</span><div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div><span class="bar-val">${esc(v)}</span></div>`;
      })
      .join("");
    $("ev-actions").innerHTML = Object.entries(r.by_action || {})
      .map(([k, v]) => {
        const pct = parseBarPct(v);
        return `<div class="bar-row"><span class="bar-label">${esc(k)}</span><div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div><span class="bar-val">${esc(v)}</span></div>`;
      })
      .join("");
  } catch (err) {
    $("eval-badge").textContent = "Not run";
    $("ev-langs").innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
  }
}

$("pin-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pin = $("pin-input").value.trim();
  const box = $("pin-result");
  const pill = $("pin-source-pill");
  try {
    const res = await api(`/api/pincodes/${encodeURIComponent(pin)}`);
    pill.textContent = res.source === "tms_live" ? "TMS Live" : "Demo Format";
    box.classList.remove("hidden", "pin-ok", "pin-bad");
    if (res.valid && res.serviceable) {
      box.classList.add("pin-ok");
      box.textContent = `✅ Pincode ${res.pincode} is valid & serviceable (${res.source}).`;
    } else if (!res.valid) {
      box.classList.add("pin-bad");
      box.textContent = `❌ Pincode ${res.pincode} is invalid — must be 6 digits (${res.source}).`;
    } else {
      box.classList.add("pin-bad");
      box.textContent = `⚠️ Pincode ${res.pincode} is valid format, but NOT serviceable (${res.source}).`;
    }
  } catch (err) {
    box.classList.remove("hidden", "pin-ok");
    box.classList.add("pin-bad");
    box.textContent = `Error: ${err.message}`;
  }
});

async function loadVoiceCalls() {
  const data = await api("/api/voice-calls");
  const items = data.items || [];
  $("voice-count").textContent = items.length;
  const list = $("voice-list");
  if (!items.length) {
    list.innerHTML = `<div class="empty-state">No voice calls queued yet. Escalate a silent thread (2nd reminder click) or click <strong>Queue Voice Call</strong> inside Ops Console.</div>`;
    return;
  }
  list.innerHTML = items
    .map((vc) => {
      const done = vc.status === "completed";
      return `
        <div class="voice-card">
          <div class="voice-top">
            <strong>${esc(vc.awb)} · ${esc(vc.brand || "Dellivery")}</strong>
            <span class="badge ${done ? "badge-resolved" : "badge-escalated"}">${esc(vc.status)}${vc.outcome ? ` · ${esc(vc.outcome)}` : ""}</span>
          </div>
          <div class="muted-text">Call ID: ${esc(vc.call_id)} · Lang: ${esc((vc.language || "en").toUpperCase())}${done ? ` · Cost: ₹${Number(vc.cost_inr).toFixed(2)}` : ""}</div>
          <div class="voice-script">${esc(vc.script)}</div>
          ${
            done
              ? ""
              : `<div class="voice-actions">
                  <button class="btn btn-primary btn-sm" data-vc="${esc(vc.call_id)}" data-out="answered_reattempt">Simulate: Re-attempt</button>
                  <button class="btn btn-ghost btn-sm" data-vc="${esc(vc.call_id)}" data-out="answered_prepaid">Simulate: Prepaid</button>
                  <button class="btn btn-warn btn-sm" data-vc="${esc(vc.call_id)}" data-out="no_answer">Simulate: No Answer</button>
                </div>`
          }
        </div>
      `;
    })
    .join("");
  list.querySelectorAll("button[data-vc]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/voice-calls/${btn.dataset.vc}/simulate`, {
        method: "POST",
        body: JSON.stringify({ outcome: btn.dataset.out }),
      });
      showToast(`Simulated call outcome: ${btn.dataset.out}`);
      await loadVoiceCalls();
      await refreshAll();
    });
  });
}

// ── Per-Brand Config Editor (G2) ──────────────────────────────────────────────

function renderBrandConfigs() {
  const grid = $("brand-grid");
  const allActions = ["reattempt", "address_update", "prepaid", "rto"];
  const allLangs = ["en", "hinglish", "hi", "ta"];
  grid.innerHTML = (state.brands || [])
    .map((b) => {
      const id = esc(b.brand.replace(/[^a-zA-Z0-9]/g, "_"));
      return `
        <form class="brand-card" data-brand="${esc(b.brand)}">
          <div class="brand-card-top">
            <h3>${esc(b.brand)}</h3>
            <span class="badge ${b.customized ? "badge-resolved" : ""}">${b.customized ? "customized" : "default"}</span>
          </div>
          <div class="form-group">
            <label for="tone-${id}">Tone</label>
            <select id="tone-${id}" name="tone">
              ${["friendly", "concise", "warm", "formal"].map((t) => `<option value="${t}" ${b.tone === t ? "selected" : ""}>${t}</option>`).join("")}
            </select>
          </div>
          <div>
            <div class="form-group"><label>Allowed actions</label></div>
            <div class="check-row">
              ${allActions.map((a) => `<label><input type="checkbox" name="action" value="${a}" ${(b.allowed_actions || []).includes(a) ? "checked" : ""} /> ${a}</label>`).join("")}
            </div>
          </div>
          <div>
            <div class="form-group"><label>Languages</label></div>
            <div class="check-row">
              ${allLangs.map((l) => `<label><input type="checkbox" name="lang" value="${l}" ${(b.languages || []).includes(l) ? "checked" : ""} /> ${l}</label>`).join("")}
            </div>
          </div>
          <label class="toggle-wrap">
            <input type="checkbox" name="allow_prepaid_switch" ${b.allow_prepaid_switch ? "checked" : ""} />
            <span>Allow prepaid link switch</span>
          </label>
          <input type="text" name="ops_note" value="${esc(b.ops_note || "")}" placeholder="Ops note…" />
          <button type="submit" class="btn btn-primary btn-sm">Save Config</button>
        </form>
      `;
    })
    .join("");

  grid.querySelectorAll("form.brand-card").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const brand = form.dataset.brand;
      const allowed_actions = [...form.querySelectorAll('input[name="action"]:checked')].map((i) => i.value);
      const languages = [...form.querySelectorAll('input[name="lang"]:checked')].map((i) => i.value);
      await api(`/api/brands/${encodeURIComponent(brand)}`, {
        method: "PUT",
        body: JSON.stringify({
          tone: form.tone.value,
          allowed_actions,
          languages,
          allow_prepaid_switch: form.allow_prepaid_switch.checked,
          max_reminders: 1,
          ops_note: form.ops_note.value.trim(),
        }),
      });
      showToast(`Saved config for ${brand}`);
      await loadBrands();
      renderBrandConfigs();
    });
  });
}

$("ops-reply-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.selectedConv) return;
  const text = $("ops-reply-input").value.trim();
  if (!text) return;
  const agent = $("ops-agent-name").value.trim() || "Gurugram Ops";
  $("ops-reply-input").value = "";
  await api(`/api/conversations/${state.selectedId}/ops-reply`, {
    method: "POST",
    body: JSON.stringify({ text, agent_name: agent }),
  });
  await refreshAll();
});

// WhatsApp Simulator controls
$("wa-conv-select").addEventListener("change", (e) => {
  if (e.target.value) selectConversation(e.target.value);
});

async function sendCustomerText(text) {
  if (!state.selectedId) {
    showToast("Select or create a conversation first");
    return;
  }
  await api(`/api/conversations/${state.selectedId}/messages`, {
    method: "POST",
    body: JSON.stringify({ text }),
  });
  await refreshAll();
}

$("wa-send-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("wa-input").value.trim();
  if (!text) return;
  $("wa-input").value = "";
  try {
    await sendCustomerText(text);
  } catch (err) {
    showToast(`Error: ${err.message}`);
  }
});

$("quick-chips").querySelectorAll(".chip").forEach((chip) => {
  chip.addEventListener("click", async () => {
    try {
      await sendCustomerText(chip.dataset.msg);
    } catch (err) {
      showToast(`Error: ${err.message}`);
    }
  });
});

// Header actions
$("btn-seed-demo").addEventListener("click", async () => {
  try {
    const res = await api("/api/demo/seed", { method: "POST" });
    showToast(`Loaded demo NDRs (${res.started_conversations.length} started)`);
    await refreshAll();
    if (!state.selectedId && state.conversations.length) {
      await selectConversation(state.conversations[0].conversation_id);
    }
  } catch (err) {
    showToast(`Seed failed: ${err.message}`);
  }
});

$("btn-connect-tms").addEventListener("click", async () => {
  $("btn-connect-tms").disabled = true;
  try {
    const res = await api("/api/demo/connect-sandbox", { method: "POST", body: JSON.stringify({}) });
    showToast(`Connected live TMS sandbox (${res.tenant_id})`);
    await loadHealth();
  } catch (err) {
    showToast(`TMS connect failed: ${err.message}`);
  } finally {
    $("btn-connect-tms").disabled = false;
  }
});

$("btn-sync-tms").addEventListener("click", async () => {
  $("btn-sync-tms").disabled = true;
  try {
    const res = await api("/api/ndrs/sync?max_pages=1", { method: "POST" });
    showToast(`Synced ${res.inserted} new NDRs from TMS (${res.seen} scanned)`);
    await refreshAll();
  } catch (err) {
    showToast(`Sync failed: ${err.message}`);
  } finally {
    $("btn-sync-tms").disabled = false;
  }
});

// New NDR Modal
const modal = $("modal-new-ndr");
$("btn-new-ndr").addEventListener("click", () => modal.classList.remove("hidden"));
$("modal-close").addEventListener("click", () => modal.classList.add("hidden"));
$("modal-cancel").addEventListener("click", () => modal.classList.add("hidden"));

$("new-ndr-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api("/api/demo/create-ndr", {
      method: "POST",
      body: JSON.stringify({
        reason_code: $("n-reason").value,
        language: $("n-lang").value,
        brand: $("n-brand").value,
        customer_name: $("n-customer").value.trim() || "Demo Customer",
        city: $("n-city").value,
      }),
    });
    modal.classList.add("hidden");
    showToast(`Created ${res.awb} (${res.source})`);
    await refreshAll();
    await selectConversation(res.conversation_id);
  } catch (err) {
    showToast(`Create failed: ${err.message}`);
  }
});

// Boot
(async () => {
  try {
    await loadBrands();
    await refreshAll();
    if (state.conversations.length) {
      await selectConversation(state.conversations[0].conversation_id);
    }
  } catch (err) {
    showToast(`Startup error: ${err.message}`);
  }
})();
