"use strict";

let MAX_OPEN_LINES = 12;

const $ = (sel) => document.querySelector(sel);
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));

let state = null;   // {lines:[{id,source,targets,locked,closed}], headphones:[{id,must,forbid}]}
let busy = false;

/* ------------------------------------------------------- calibration (校线) */

// Records live only in this page's memory: [{mic, hp, heard}], one answer
// per (mic, hp) pair (a new answer edits the old one).  `fp` is the wiring
// fingerprint the records were gathered against; any wiring/headphone edit
// restarts the session (brief: 接法有变就重新开始校线).
let calib = {
  records: [],
  result: null,          // analysis dict from /api/calibrate/analyze
  fp: null,
  notice: "",
  busy: false,
  seq: 0,                // stale-response guard
};

function allMicNames() {
  const names = new Set();
  if (!state) return [];
  state.headphones.forEach((hp) => {
    [...(hp.must || []), ...(hp.forbid || [])].forEach((m) => names.add(m));
  });
  state.lines.forEach((ln) => names.add(ln.source));
  return [...names].filter(Boolean);
}

function wiringFingerprint() {
  if (!state) return "";
  return JSON.stringify({
    lines: state.lines.map((ln) => [
      ln.id, ln.source, [...ln.targets], !!ln.locked, !!ln.closed,
    ]),
    hps: state.headphones.map((hp) => hp.id),
  });
}

/* Any change to the table wiring or the headphone roster invalidates the
   calibration session.  Called after every server adopt and every local
   edit that mutates the model. */
function checkCalibReset() {
  if (!state) return;
  const fp = wiringFingerprint();
  if (calib.fp !== null && fp === calib.fp) return;
  const hadSession = calib.records.length > 0 || !!calib.result;
  calib.seq += 1;
  calib.busy = false;  // discard any in-flight analysis for the old wiring
  calib.records = [];
  calib.result = null;
  calib.fp = fp;
  calib.notice = hadSession
    ? "接线表或耳机名单已有改动，校线按新接法重新开始，之前的试听记录已清空。"
    : "";
  renderCalibration();
}

/* ------------------------------------------------------------------ model */

function openLines() {
  return state.lines.filter((ln) => !ln.closed);
}

function nextId(prefix, used) {
  let n = 1;
  while (used.has(`${prefix}${n}`)) n += 1;
  return `${prefix}${n}`;
}

function bodyFor(extra) {
  return {
    lines: state.lines.map((ln) => ({
      id: ln.id,
      source: ln.source,
      targets: [...ln.targets],
      locked: !!ln.locked,
      closed: !!ln.closed,
    })),
    headphones: state.headphones.map((hp) => ({
      id: hp.id,
      must: [...hp.must],
      forbid: [...hp.forbid],
    })),
    ...extra,
  };
}

async function loadMeta() {
  try {
    const res = await fetch("/api/meta");
    const meta = await res.json();
    if (Number.isInteger(meta.max_lines) && meta.max_lines > 0) {
      MAX_OPEN_LINES = meta.max_lines;
      $("#meta").textContent = `最多 ${MAX_OPEN_LINES} 条送声线路`;
    }
  } catch {
    /* keep the default cap */
  }
}

function parseNames(text) {
  return String(text ?? "").split(/[,，、]/).map((s) => s.trim()).filter(Boolean);
}

/* Replace the whole page state with the server's view and re-render.
   Any local draft is dropped: rejected edits are rolled back this way. */
function adopt(draft) {
  state = {
    lines: draft.lines.map((ln) => ({
      id: ln.id, source: ln.source, targets: [...ln.targets],
      locked: !!ln.locked, closed: !!ln.closed,
    })),
    headphones: draft.headphones.map((hp) => ({
      id: hp.id, must: [...hp.must], forbid: [...hp.forbid],
    })),
  };
  renderLines();
  renderHeadphones();
  checkCalibReset();
}

/* ----------------------------------------------------------------- render */

function renderLines() {
  const list = $("#line-list");
  list.innerHTML = state.lines.map((ln, idx) => `
    <li class="line-row ${ln.locked ? "is-locked" : ""} ${ln.closed ? "is-closed" : ""}">
      <input type="text" class="line-id" value="${esc(ln.id)}"
             aria-label="线路编号" placeholder="编号">
      <input type="text" class="line-src" value="${esc(ln.source)}"
             aria-label="送声话筒" placeholder="话筒">
      <span class="arrow">→</span>
      <input type="text" class="line-tgt" value="${esc(ln.targets.join("、"))}"
             aria-label="接收耳机，多个用逗号分隔" placeholder="耳机（可多个）">
      <label class="toggle" title="勾选后这条线在方案中永远不会被切断">
        <input type="checkbox" class="line-locked" ${ln.locked ? "checked" : ""}
               ${ln.closed ? "disabled" : ""}> 不能关
      </label>
      <span class="row-actions">
        ${ln.closed
          ? `<button class="btn mini" type="button" data-act="reopen">恢复</button>`
          : `<button class="btn mini" type="button" data-act="trial">试关</button>`}
        <button class="icon-btn" type="button" data-act="remove"
                title="移除这条线路">✕</button>
      </span>
    </li>`).join("");

  list.querySelectorAll(".line-row").forEach((row, idx) => {
    const ln = state.lines[idx];
    row.querySelector(".line-id").addEventListener("input", (e) => { ln.id = e.target.value; checkCalibReset(); });
    row.querySelector(".line-src").addEventListener("input", (e) => { ln.source = e.target.value; checkCalibReset(); });
    row.querySelector(".line-tgt").addEventListener("input", (e) => { ln.targets = parseNames(e.target.value); checkCalibReset(); });
    row.querySelector(".line-locked").addEventListener("change", (e) => { ln.locked = e.target.checked; renderLines(); checkCalibReset(); });
    row.querySelectorAll("[data-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.act === "trial") trialClose(ln.id);
        if (btn.dataset.act === "reopen") reopenLine(ln.id);
        if (btn.dataset.act === "remove") removeLine(ln.id);
      });
    });
  });

  const open = openLines().length;
  $("#add-line").disabled = state.lines.length >= MAX_OPEN_LINES;
  $("#meta").textContent =
    `已开 ${open} / ${MAX_OPEN_LINES} 条 · 已录入 ${state.lines.length} 条`;
}

function renderHeadphones() {
  const list = $("#hp-list");
  list.innerHTML = state.headphones.map((hp, idx) => `
    <li class="hp-row">
      <div class="hp-head">
        <input type="text" class="hp-id" value="${esc(hp.id)}"
               aria-label="耳机名称" placeholder="耳机名称">
        <span style="flex:1"></span>
        <button class="btn mini" type="button" data-act="save">保存名单</button>
        <button class="icon-btn" type="button" data-act="remove-hp"
                title="移除这副耳机">✕</button>
      </div>
      <div class="hp-fields">
        <label>必听
          <input type="text" class="hp-must" value="${esc(hp.must.join("、"))}"
                 placeholder="Vocal、Kick">
        </label>
        <label>禁听
          <input type="text" class="hp-forbid" value="${esc(hp.forbid.join("、"))}"
                 placeholder="Click、GTR">
        </label>
      </div>
    </li>`).join("");

  list.querySelectorAll(".hp-row").forEach((row, idx) => {
    const hp = state.headphones[idx];
    row.querySelector(".hp-id").addEventListener("input", (e) => { hp.id = e.target.value; checkCalibReset(); });
    // must/forbid are drafts until “保存名单” is pressed, so a rejected edit
    // can be rolled back by re-rendering the server's unchanged state.
    row.querySelector('[data-act="save"]').addEventListener("click", () => {
      saveRules(hp.id, parseNames(row.querySelector(".hp-must").value),
                parseNames(row.querySelector(".hp-forbid").value));
    });
    row.querySelector('[data-act="remove-hp"]').addEventListener("click", () => {
      state.headphones = state.headphones.filter((h) => h !== hp);
      renderHeadphones();
      checkCalibReset();
      refresh();
    });
  });
}

function fillTrialSelect() {
  const select = $("#trial-line");
  if (!select) return;
  const usable = openLines().filter((ln) => !ln.locked);
  select.innerHTML = usable.length
    ? usable.map((ln) => `<option value="${esc(ln.id)}">${esc(ln.id)} · ${esc(ln.source)} → ${esc(ln.targets.join("、"))}</option>`).join("")
    : `<option value="">没有可试关的线路</option>`;
  $("#trial-run").disabled = !usable.length;
}

function renderResult(data) {
  const box = $("#result");
  if (!data) { box.innerHTML = ""; return; }
  if (!data.solution) {
    box.innerHTML = `<div class="summary bad"><h3>没有排到方案</h3>
      <p>请先修正录入内容再计算。</p></div>`;
    return;
  }
  const sol = data.solution;
  if (!sol.feasible) {
    box.innerHTML = `
      <div class="summary bad">
        <h3>排不出隔离方案</h3>
        <p>${esc(sol.reason || "无法完成隔离。")}</p>
        <p class="hint">可试关线路或改必听/禁听名单；只受理改后仍能完成隔离的改动。</p>
      </div>`;
    return;
  }
  const cut = data.plan || [];
  const cutIds = new Set(sol.cut);
  const rows = (data.verification || []).map((row) => `
    <tr>
      <td><strong>${esc(row.id)}</strong></td>
      <td class="mono">${esc(row.must.join("、")) || "—"}</td>
      <td class="mono">${esc(row.heard.join("、")) || "—"}</td>
      <td class="mono">${esc(row.forbid.join("、")) || "—"}</td>
      <td class="${row.ok ? "ok" : "bad"}">${row.ok ? "✔ 无串音" : "✘ 未隔离"}</td>
    </tr>`).join("");

  box.innerHTML = `
    <div class="summary">
      <h3>隔离成功 · 关 ${cut.length} 条线，保住全部必听话筒</h3>
      <p>${cut.length
        ? "关：" + cut.map((c) => `<span class="mono">${esc(c.text)}</span>`).join("；")
        : "无需关线，当前接法已经隔离。"}</p>
      <div class="chips">
        ${state.lines.map((ln) => cutIds.has(ln.id)
          ? `<span class="chip cut">关 ${esc(ln.id)}</span>`
          : `<span class="chip keep">留 ${esc(ln.id)}${ln.closed ? "（原本已关）" : ""}</span>`).join("")}
      </div>
    </div>
    <table>
      <thead><tr><th>耳机</th><th>必听</th><th>实际收到</th><th>禁听</th><th>结论</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <div class="trial">
      <select id="trial-line" aria-label="选择要试关的线路"></select>
      <button class="btn" type="button" id="trial-run">试关这条线</button>
      <span class="hint">关后仍能完成隔离才受理；否则保留原接法与名单。</span>
    </div>`;
  fillTrialSelect();
  $("#trial-run").addEventListener("click", () => {
    const lineId = $("#trial-line").value;
    if (lineId) trialClose(lineId);
  });
}

function setStatus(text, kind) {
  const el = $("#status");
  el.textContent = text || "";
  el.className = `status ${kind || ""}`;
}

/* ------------------------------------------------------------------- api */

async function postJSON(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data;
  try {
    data = await res.json();
  } catch {
    data = { ok: false, error: `服务器返回异常（HTTP ${res.status}）` };
  }
  return { status: res.status, data };
}

function adoptServerState(data) {
  if (!data || !data.state) return;
  adopt(data.state);
}

function showError(data) {
  const msg = data && data.error ? data.error : "请求失败";
  setStatus(msg, "bad");
  if (data && data.state) adoptServerState(data);
}

/* --------------------------------------------------------------- actions */

async function refresh() {
  if (busy || !state) return;
  busy = true;
  setStatus("正在计算最少关线方案…", "work");
  try {
    const { status, data } = await postJSON("/api/solve", bodyFor());
    if (status !== 200) { showError(data); return; }
    adoptServerState(data);
    renderResult(data);
    setStatus(data.solution.feasible
      ? "已排出最少关线方案。"
      : "排不出方案，请调整接法或名单。",
      data.solution.feasible ? "ok" : "bad");
  } catch {
    setStatus("网络错误，无法计算。", "bad");
  } finally {
    busy = false;
  }
}

async function trialClose(lineId) {
  if (busy || !state) return;
  busy = true;
  setStatus(`正在试关 ${lineId}…`, "work");
  try {
    const { status, data } = await postJSON("/api/trial-close",
      bodyFor({ line_id: lineId }));
    if (status === 200) {
      adoptServerState(data);
      renderResult(data);
      setStatus(data.reason || "试关已受理。", "ok");
    } else if (status === 409 && data && data.state) {
      // Rejected: server returned the untorched wiring and its plan.
      adoptServerState(data);
      renderResult(data);
      setStatus(data.reason || "试关未受理，已保留原接法。", "bad");
    } else {
      showError(data);
    }
  } catch {
    setStatus("网络错误，试关未生效。", "bad");
  } finally {
    busy = false;
  }
}

async function saveRules(hpId, must, forbid) {
  if (busy || !state) return;
  busy = true;
  setStatus(`正在核对「${hpId}」的名单…`, "work");
  try {
    const { status, data } = await postJSON("/api/update-rules",
      bodyFor({ headphone_id: hpId, must, forbid }));
    if (status === 200) {
      adoptServerState(data);
      renderResult(data);
      setStatus(data.reason || "名单已更新。", "ok");
    } else if (status === 409 && data && data.state) {
      adoptServerState(data);
      renderResult(data);
      setStatus(data.reason || "名单改动未受理，已退回原名单。", "bad");
    } else {
      showError(data);
    }
  } catch {
    setStatus("网络错误，名单未改动。", "bad");
  } finally {
    busy = false;
  }
}

async function reopenLine(lineId) {
  if (busy || !state) return;
  const line = state.lines.find((ln) => ln.id === lineId);
  if (!line) return;
  line.closed = false;
  renderLines();
  busy = true;
  setStatus(`正在恢复 ${lineId}…`, "work");
  try {
    const { status, data } = await postJSON("/api/solve", bodyFor());
    if (status !== 200) { showError(data); return; }
    adoptServerState(data);
    renderResult(data);
    setStatus(data.solution.feasible
      ? `线路 ${lineId} 已恢复，方案已重算。`
      : `线路 ${lineId} 已恢复，但当前无法隔离。`,
      data.solution.feasible ? "ok" : "bad");
  } catch {
    setStatus("网络错误，恢复未生效。", "bad");
  } finally {
    busy = false;
  }
}

function removeLine(lineId) {
  state.lines = state.lines.filter((ln) => ln.id !== lineId);
  renderLines();
  checkCalibReset();
  refresh();
}

function addLine() {
  if (state.lines.length >= MAX_OPEN_LINES) return;
  const used = new Set(state.lines.map((ln) => ln.id));
  state.lines.push({
    id: nextId("L", used), source: "", targets: [], locked: false, closed: false,
  });
  renderLines();
  checkCalibReset();
}

function addHeadphone() {
  const used = new Set(state.headphones.map((hp) => hp.id));
  state.headphones.push({ id: nextId("HP", used), must: [], forbid: [] });
  renderHeadphones();
  checkCalibReset();
}

/* ------------------------------------------------------- calibration UI */

function calSelectedPair() {
  return { mic: $("#cal-mic").value || "", hp: $("#cal-hp").value || "" };
}

function renderCalibration() {
  const panel = $("#cal-panel");
  if (!panel || !state) return;

  // Rebuild the dropdowns but keep the engineer's current choice.
  const prevMic = $("#cal-mic") ? $("#cal-mic").value : "";
  const prevHp = $("#cal-hp") ? $("#cal-hp").value : "";
  const mics = allMicNames();
  const hps = state.headphones.map((hp) => hp.id);

  const micSel = $("#cal-mic");
  micSel.innerHTML = mics.length
    ? mics.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("")
    : `<option value="">（请先录入话筒）</option>`;
  micSel.value = prevMic && mics.includes(prevMic) ? prevMic : (mics[0] || "");

  const hpSel = $("#cal-hp");
  hpSel.innerHTML = hps.length
    ? hps.map((h) => `<option value="${esc(h)}">${esc(h)}</option>`).join("")
    : `<option value="">（请先添加耳机）</option>`;
  hpSel.value = prevHp && hps.includes(prevHp) ? prevHp : (hps[0] || "");

  const noPair = !micSel.value || !hpSel.value;
  $("#cal-heard").disabled = calib.busy || noPair;
  $("#cal-not-heard").disabled = calib.busy || noPair;
  $("#cal-clear").disabled = calib.busy || calib.records.length === 0;
  $("#cal-sample").disabled = calib.busy;

  const notice = $("#cal-notice");
  if (calib.notice) {
    notice.textContent = calib.notice;
    notice.hidden = false;
  } else {
    notice.hidden = true;
    notice.textContent = "";
  }

  renderCalRecords();
  renderCalAnalysis();
}

function renderCalRecords() {
  const box = $("#cal-records");
  if (!box) return;
  if (!calib.records.length) {
    box.innerHTML = `<li class="cal-empty">还没有试听记录：选好话筒和耳机，让该话筒单独发声，再点「听到了」或「没听到」；记错了可随时改判或删除。</li>`;
    return;
  }
  box.innerHTML = calib.records.map((r, i) => `
    <li class="cal-record ${r.heard ? "is-yes" : "is-no"}">
      <span class="cal-pair"><span class="mono">${esc(r.mic)}</span>
        <span class="cal-arrow">→</span><strong>${esc(r.headphone)}</strong></span>
      <span class="badge ${r.heard ? "badge-yes" : "badge-no"}">${r.heard ? "听到" : "没听到"}</span>
      <span class="cal-rec-spacer"></span>
      <button class="btn mini" type="button" data-cal-rec="flip" data-i="${i}"
              ${calib.busy ? "disabled" : ""}>改为${r.heard ? "没听到" : "听到"}</button>
      <button class="icon-btn" type="button" data-cal-rec="del" data-i="${i}"
              title="删除这条记录" ${calib.busy ? "disabled" : ""}>✕</button>
    </li>`).join("");

  box.querySelectorAll("[data-cal-rec]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const i = Number(btn.dataset.i);
      if (btn.dataset.calRec === "flip") flipCalRecord(i);
      else deleteCalRecord(i);
    });
  });
}

function candidateCards(cands) {
  return `<div class="cal-cands">${cands.map((c) => `
    <div class="cal-cand ${c.kind === "table" ? "is-table" : "is-flip"}">
      <div class="cal-cand-head">
        <span class="cal-dot ${c.kind === "table" ? "dot-table" : "dot-flip"}"></span>
        <strong>${esc(c.title)}</strong>
        <span class="cal-cand-tag">${c.kind === "table" ? "接线表无错" : "待查错线"}</span>
      </div>
      <p>${esc(c.detail)}</p>
    </div>`).join("")}</div>`;
}

function renderCalAnalysis() {
  const box = $("#cal-analysis");
  if (!box) return;
  if (calib.busy) {
    box.innerHTML = `<div class="cal-busy">正在按全部记录核对可能接法并计算最优下一步…</div>`;
    return;
  }
  const a = calib.result;
  if (!a) {
    box.innerHTML = `
      <div class="cal-placeholder">
        <p>排查模型：接线表要么<b>全对</b>，要么恰有<b>一条未锁定线路</b>的实际开关与表上相反——表上已关的线也算（可能实际开着）；标记「不能关」的锁定线不参与。</p>
        <p>每次试听只让一个话筒发声。只要存在一条<b>实际开着</b>的线把它送到所选耳机，就记「听到」。记录后这里会列出符合全部记录的所有可能（含接线表全对），并在仍可区分时推荐最坏情况下试听次数最少的下一组话筒/耳机。</p>
      </div>`;
    return;
  }

  if (a.status === "contradiction") {
    box.innerHTML = `
      <div class="cal-banner bad">
        <h3>没有接法能解释这些记录</h3>
        <p>${esc(a.reason)}</p>
        <ul class="cal-hints">${(a.hints || []).map((h) => `<li>${esc(h)}</li>`).join("")}</ul>
        <p class="hint">可在上方记录上直接改判或删除；若接线刚被改动，校线已按新接法重启。</p>
      </div>`;
    return;
  }

  if (a.status === "indistinguishable") {
    box.innerHTML = `
      <div class="cal-banner warn">
        <h3>剩下的可能已无法靠试听区分</h3>
        <p>${esc(a.reason)}</p>
        ${candidateCards(a.candidates)}
        <ul class="cal-hints">${(a.hints || []).map((h) => `<li>${esc(h)}</li>`).join("")}</ul>
      </div>`;
    return;
  }

  if (a.status === "identified") {
    const only = a.candidates[0];
    if (only.kind === "table") {
      box.innerHTML = `
        <div class="cal-banner ok">
          <h3>结论：接线表全对，没有确定的错线</h3>
          <p>${esc(a.reason)}</p>
          ${candidateCards(a.candidates)}
        </div>`;
      return;
    }
    box.innerHTML = `
      <div class="cal-banner ok">
        <h3>已确定唯一错线：${esc(only.line_id)}</h3>
        <p>${esc(a.reason)}</p>
        ${candidateCards(a.candidates)}
        <div class="cal-backfill">
          <button class="btn primary" type="button" id="cal-backfill">回填 ${esc(only.line_id)} 的实际开关，并重算隔离</button>
          <span class="hint">回填是对接线表的更正：会把该线开关改成实际位置；即使按新接法无法隔离，回填的开关也会保留，并在下方隔离方案里说明原因。</span>
        </div>
      </div>`;
    $("#cal-backfill").addEventListener("click", () => calBackfill(only.line_id));
    return;
  }

  // exploring: several consistent wirings, listening can still separate them.
  const rec = a.recommendation;
  box.innerHTML = `
    <div class="cal-banner info">
      <h3>符合全部记录的可能：${a.candidate_count} 种（假设空间共 ${a.hypothesis_count} 种，含接线表全对）</h3>
      <p>${esc(a.reason)}</p>
      ${rec ? `
      <div class="cal-rec">
        <div class="cal-rec-title">推荐下一次试听：<span class="mono cal-rec-pair">${esc(rec.mic)} → ${esc(rec.headphone)}</span></div>
        <p class="hint">采用最优排查策略，最坏情况下<b>总共还需 ${rec.worst_case_tests} 次</b>试听即可定论（含这一次）。
          若记「听到」：还有 ${rec.heard_count} 种可能，之后最坏再需 ${rec.remaining_if_heard} 次；
          若记「没听到」：还有 ${rec.not_heard_count} 种可能，之后最坏再需 ${rec.remaining_if_not_heard} 次。</p>
        <button class="btn mini primary" type="button" id="cal-use-rec">选用这组话筒 / 耳机</button>
      </div>` : ""}
      ${candidateCards(a.candidates)}
    </div>`;
  const useBtn = $("#cal-use-rec");
  if (useBtn && rec) {
    useBtn.addEventListener("click", () => {
      const micSel = $("#cal-mic");
      const hpSel = $("#cal-hp");
      if ([...micSel.options].some((o) => o.value === rec.mic)) micSel.value = rec.mic;
      if ([...hpSel.options].some((o) => o.value === rec.headphone)) hpSel.value = rec.headphone;
      micSel.focus();
    });
  }
}

function upsertCalRecord(mic, hp, heard) {
  const i = calib.records.findIndex((r) => r.mic === mic && r.headphone === hp);
  if (i >= 0) calib.records[i] = { mic, hp, heard };
  else calib.records.push({ mic, hp, heard });
  runCalAnalysis();
}

function flipCalRecord(i) {
  const rec = calib.records[i];
  if (!rec) return;
  rec.heard = !rec.heard;
  runCalAnalysis();
}

function deleteCalRecord(i) {
  calib.records.splice(i, 1);
  if (calib.records.length === 0) {
    calib.result = null;
    calib.seq += 1;
    renderCalibration();
  } else {
    runCalAnalysis();
  }
}

function clearCalRecords() {
  calib.records = [];
  calib.result = null;
  calib.notice = "";
  calib.seq += 1;
  renderCalibration();
}

async function runCalAnalysis() {
  if (calib.busy || !state) return;
  const seq = ++calib.seq;
  calib.busy = true;
  renderCalibration();
  try {
    const { status, data } = await postJSON("/api/calibrate/analyze",
      bodyFor({ records: calib.records }));
    if (seq !== calib.seq) return;  // wiring changed / session reset meanwhile
    if (status !== 200 || !data.ok) {
      calib.result = {
        status: "contradiction",
        reason: (data && data.error) || "校线分析请求失败。",
        hints: ["请检查页面录入后重试。"],
        candidates: [],
      };
    } else {
      calib.result = data.analysis;
      calib.fp = wiringFingerprint();
      calib.notice = "";
    }
  } catch {
    if (seq === calib.seq) {
      calib.result = {
        status: "contradiction", reason: "网络错误，校线分析未完成。",
        hints: ["请确认服务正在运行后重试。"], candidates: [],
      };
    }
  } finally {
    if (seq === calib.seq) {
      calib.busy = false;
      renderCalibration();
    }
  }
}

async function calBackfill(lineId) {
  if (calib.busy || !state) return;
  calib.busy = true;
  renderCalibration();
  try {
    const { status, data } = await postJSON("/api/calibrate/backfill",
      bodyFor({ records: calib.records, line_id: lineId }));
    if (status === 200 && data.accepted !== false && data.state) {
      // The server corrected the table switch and recomputed isolation.
      adoptServerState(data);   // checkCalibReset restarts the session
      renderResult(data);       // refresh panel 4 with the new plan/verification
      const feasible = data.solution && data.solution.feasible;
      calib.records = [];
      calib.result = null;
      calib.fp = wiringFingerprint();
      calib.notice = feasible
        ? `已回填错线 ${lineId} 的实际开关，接线表已更正；按新接法重算隔离成功。`
        : `已回填错线 ${lineId} 的实际开关，接线表已更正（开关按要求保留，未因无解回退）。重算结果：${data.solution.reason || "当前接法无法隔离。"}`;
      setStatus(data.reason || "已回填实际开关并重算隔离。", feasible ? "ok" : "bad");
      renderCalibration();
    } else if (data && data.analysis) {
      calib.result = data.analysis;
      setStatus(data.reason || data.error || "回填未受理。", "bad");
      renderCalibration();
    } else {
      setStatus((data && data.error) || "回填未受理。", "bad");
      renderCalibration();
    }
  } catch {
    setStatus("网络错误，回填未执行。", "bad");
    renderCalibration();
  } finally {
    calib.busy = false;
    renderCalibration();
  }
}

async function loadCalSample() {
  if (calib.busy) return;
  calib.busy = true;
  setStatus("正在载入校线示例接法…", "work");
  renderCalibration();
  try {
    const res = await fetch("/api/calibrate/sample");
    const data = await res.json();
    if (!data.ok || !data.state) throw new Error("bad cal sample");
    adoptServerState(data);
    calib.records = [];
    calib.result = null;
    calib.fp = wiringFingerprint();
    calib.notice = "已载入校线示例：可直接按推荐测试，或手动选「Kick → Drummer」试听共享送声。";
    renderCalibration();
    await refresh();
    setStatus("校线示例已载入，开始记录试听结果吧。", "ok");
  } catch {
    setStatus("校线示例载入失败。", "bad");
  } finally {
    calib.busy = false;
    renderCalibration();
  }
}

/* --------------------------------------------------------------- startup */

async function loadSample() {
  busy = true;
  setStatus("正在载入示例接法…", "work");
  try {
    const res = await fetch("/api/sample");
    const data = await res.json();
    adoptServerState(data);
  } catch {
    setStatus("示例接法载入失败。", "bad");
  } finally {
    busy = false;
  }
  await refresh();
}

function clearAll() {
  state = {
    lines: [{ id: "L1", source: "", targets: [], locked: false, closed: false }],
    headphones: [{ id: "HP1", must: [], forbid: [] }],
  };
  calib.records = [];
  calib.result = null;
  calib.fp = null;
  calib.notice = "";
  calib.seq += 1;
  renderLines();
  renderHeadphones();
  renderCalibration();
  setStatus("已清空，请录入线路和名单。", "");
  $("#result").innerHTML = "";
}

document.addEventListener("DOMContentLoaded", async () => {
  await loadMeta();
  document.querySelector(".panel:nth-child(2) .panel-head")
    .insertAdjacentHTML("beforeend",
      `<button class="btn ghost" type="button" id="add-hp">+ 添加耳机</button>`);
  $("#add-line").addEventListener("click", addLine);
  $("#add-hp").addEventListener("click", addHeadphone);
  $("#run").addEventListener("click", refresh);

  $("#cal-heard").addEventListener("click", () => {
    const pair = calSelectedPair();
    if (pair.mic && pair.hp) upsertCalRecord(pair.mic, pair.hp, true);
  });
  $("#cal-not-heard").addEventListener("click", () => {
    const pair = calSelectedPair();
    if (pair.mic && pair.hp) upsertCalRecord(pair.mic, pair.hp, false);
  });
  $("#cal-clear").addEventListener("click", clearCalRecords);
  $("#cal-sample").addEventListener("click", loadCalSample);
  renderCalibration();

  const toolbar = document.querySelector(".toolbar");
  const demo = document.createElement("button");
  demo.className = "btn ghost";
  demo.type = "button";
  demo.textContent = "示例接法";
  demo.addEventListener("click", loadSample);
  const clear = document.createElement("button");
  clear.className = "btn ghost";
  clear.type = "button";
  clear.textContent = "清空";
  clear.addEventListener("click", clearAll);
  toolbar.append(demo, clear);

  loadSample();
});
