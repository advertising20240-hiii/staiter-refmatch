"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const ST = { match: "сопоставлено", review: "на проверке", new: "новая" };
const ORIGIN = { auto: "авто", decision: "решение сотрудника", revoked: "решение отменено", changed: "запись изменилась", stale: "цель удалена" };
const ET = { nomenclature: "номенклатура", counterparty: "контрагенты", unit: "единицы" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const userInput = $("#user");
userInput.value = localStorage.getItem("refmatch.user") || "";
userInput.addEventListener("change", () => localStorage.setItem("refmatch.user", userInput.value.trim()));

function toast(msg, err = false) {
  const d = document.createElement("div");
  d.textContent = msg;
  if (err) d.className = "err";
  $("#toast").appendChild(d);
  setTimeout(() => d.remove(), err ? 7000 : 3500);
}

async function api(path, opts = {}) {
  const headers = Object.assign({ "X-User": encodeURIComponent(userInput.value.trim() || "anonymous") }, opts.headers || {});
  const key = localStorage.getItem("refmatch.apikey");
  if (key) headers["X-API-Key"] = key;
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.json); }
  const r = await fetch(path, { method: opts.method || (opts.body ? "POST" : "GET"), headers, body: opts.body });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && !opts.retried) {
    const k = prompt("Сервис защищён ключом API (REFMATCH_API_KEY). Введите ключ:");
    if (k) { localStorage.setItem("refmatch.apikey", k.trim()); return api(path, Object.assign({}, opts, { retried: true })); }
  }
  if (!r.ok) { const m = data.error || r.statusText; toast(m, true); const e = new Error(m); e.status = r.status; throw e; }
  return data;
}

// Server time is UTC; show it in the employee's local time zone.
function localTime(ts) {
  if (!ts) return "";
  const d = new Date(/Z|[+-]\d\d:?\d\d$/.test(ts) ? ts : ts + "Z");
  return isNaN(d) ? ts.slice(0, 19).replace("T", " ") : d.toLocaleString("ru-RU");
}

function needUser() {
  if (!userInput.value.trim()) { toast("Укажите сотрудника в правом верхнем углу — имя пишется в журнал решений", true); userInput.focus(); return false; }
  return true;
}

// ---- tabs
$$("nav button").forEach((b) => b.addEventListener("click", () => {
  $$("nav button").forEach((x) => x.classList.toggle("active", x === b));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === b.dataset.tab));
  ({ review: loadReview, results: loadImports, decisions: loadDecisions, settings: loadSettings, audit: loadAudit }[b.dataset.tab] || (() => {}))();
}));

async function health() {
  try {
    const h = await api("/health");
    const c = h.reference_counts;
    $("#health").textContent = `справочник: ${c.nomenclature} ном. · ${c.counterparty} контр. · ${c.unit} ед.`;
  } catch (e) { /* shown by toast */ }
  try { const q = await api("/api/v1/reviews?limit=5000"); $("#qcount").textContent = q.length || ""; } catch (e) {}
}

// ---- upload
$("#refForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const et = f.get("entity_type"); f.delete("entity_type");
  const r = await api(`/api/v1/reference/${et}/file`, { body: f });
  $("#refOut").innerHTML = `Загружено записей: <b>${r.received}</b>, всего в справочнике: <b>${r.total}</b>.<div class="kv">Колонки: ${esc(Object.entries(r.columns).map(([h, f]) => `${h} → ${f}`).join(", "))}</div>`;
  health();
});

$("#impForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const et = f.get("entity_type"); f.delete("entity_type");
  const r = await api(`/api/v1/imports/${et}/file`, { body: f });
  $("#impOut").innerHTML = summaryHtml(r) + `<p><button onclick="openImport(${r.import_id})">Открыть результаты</button></p>`;
  health();
});

function summaryHtml(r) {
  const s = r.stats, n = r.n_records;
  const p = (x) => n ? ` <span class="muted">${(100 * x / n).toFixed(1)}%</span>` : "";
  const dec = (s.by_origin && s.by_origin.decision) ? `<div class="kv">из них по сохранённым решениям сотрудников: ${s.by_origin.decision}</div>` : "";
  return `<div class="stats">
    <div class="stat">Записей<b>${n}</b></div>
    <div class="stat"><span class="st match">сопоставлено</span><b>${s.match}${p(s.match)}</b></div>
    <div class="stat"><span class="st review">на проверке</span><b>${s.review}${p(s.review)}</b></div>
    <div class="stat"><span class="st new">новые</span><b>${s.new}${p(s.new)}</b></div>
    <div class="stat">Время<b>${r.duration_ms != null ? (r.duration_ms / 1000).toFixed(2) + " с" : "—"}</b></div></div>${dec}
    ${(r.warnings || []).length ? `<div class="kv">Предупреждения: ${esc(r.warnings.slice(0, 5).join("; "))}</div>` : ""}`;
}

// ---- candidates rendering
function explHtml(lines) {
  return `<ul class="expl">${lines.map((l) => `<li class="${l.startsWith("+") ? "pos" : l.startsWith("−") ? "neg" : ""}">${esc(l)}</li>`).join("")}</ul>`;
}
function recLine(r) {
  if (!r) return "";
  const parts = [r.code && `код ${r.code}`, r.unit && `ед. ${r.unit}`, r.bin && `БИН ${r.bin}`, r.group && r.group].filter(Boolean);
  return `<div class="kv">${esc(parts.join(" · "))}</div>`;
}
function candHtml(c, row, idx) {
  const feats = (c.matched_features || []).map((f) => `<span class="feat">${{ code: "код", bin: "БИН", name: "наименование", unit: "единица", group: "группа", attributes: "атрибуты" }[f] || f}</span>`).join("");
  const same = c.same_entity_ids && c.same_entity_ids.length ? `<div class="kv">другие карточки того же контрагента: ${esc(c.same_entity_ids.join(", "))}</div>` : "";
  const conv = c.unit_conversion && c.unit_conversion.status === "convert" ? `<div class="kv">пересчёт: ×${c.unit_conversion.factor}</div>` : "";
  return `<div class="cand"><div><div class="score">${c.score.toFixed(2)}</div><div class="bar"><i style="width:${Math.round(c.score * 100)}%"></i></div></div>
    <div><b>${esc((c.record || {}).name || c.id)}</b> <span class="muted">${esc(c.id)}</span> ${feats}${recLine(c.record)}${same}${conv}${explHtml(c.explanation || [])}</div>
    <div class="actions">${row ? `<button data-act="decide" data-imp="${row.import_id}" data-row="${row.row_no}" data-action="${idx === 0 && row.best_id === c.id ? "confirm" : "choose"}" data-target="${esc(c.id)}">Это она</button>` : ""}</div></div>`;
}

// ---- review queue
async function loadReview() {
  const et = $("#rvType").value;
  const rows = await api(`/api/v1/reviews?limit=300${et ? "&entity_type=" + et : ""}`);
  $("#qcount").textContent = rows.length || "";
  if (!rows.length) { $("#rvList").innerHTML = `<p class="muted">Очередь пуста.</p>`; return; }
  $("#rvList").innerHTML = rows.map((r) => itemHtml(r)).join("");
}
const seenDecision = new Map();   // "import-row" -> decision id the reviewer saw when the card was drawn
function expectedOf(r) { return ["decision", "changed", "stale"].includes(r.origin) && r.decision_id ? r.decision_id : 0; }
function itemHtml(r) {
  seenDecision.set(`${r.import_id}-${r.row_no}`, expectedOf(r));
  const inc = r.incoming;
  return `<div class="item" id="it-${r.import_id}-${r.row_no}"><div class="head"><div>
      <span class="st ${r.status}">${ST[r.status]}</span> <span class="kv">загрузка №${r.import_id}, строка ${r.row_no}, ${esc(inc.source || "")} · ${ORIGIN[r.origin] || r.origin}</span>
      <div class="name">${esc(inc.name)}</div>${recLine(inc)}
      ${r.reasons.map((x) => `<div class="reason">${esc(x)}</div>`).join("")}</div>
      <div class="actions"><button class="danger" onclick="decide(${r.import_id},${r.row_no},'reject')">Нет совпадения — новая запись</button>
      <button class="ghost" onclick="chooseOther(${r.import_id},${r.row_no})">Выбрать другую запись…</button></div></div>
      ${r.candidates.map((c, i) => candHtml(c, r, i)).join("") || `<p class="muted">Кандидатов нет.</p>`}</div>`;
}
$("#rvReload").addEventListener("click", loadReview);
$("#rvType").addEventListener("change", loadReview);

async function decide(importId, rowNo, action, targetId) {
  if (!needUser()) return;
  let unit_factor = null;
  const row = await api(`/api/v1/imports/${importId}/results/${rowNo}`);
  const cand = row.candidates.find((c) => c.id === targetId);
  if (action !== "reject" && cand && cand.unit_conversion && ["incompatible", "unknown"].includes(cand.unit_conversion.status)) {
    const v = prompt(`${cand.unit_conversion.detail}.\nУкажите, сколько «${(cand.record || {}).unit || "?"}» в одной «${row.incoming.unit || "?"}» (например, плотность), или оставьте пустым:`);
    if (v) unit_factor = parseFloat(v.replace(",", "."));
  }
  // optimistic lock: the server answers 409 if someone else decided this record since the row was loaded
  const key = `${importId}-${rowNo}`;
  const expected_decision_id = seenDecision.has(key) ? seenDecision.get(key) : expectedOf(row);
  const body = { import_id: importId, row_no: rowNo, action, target_id: targetId || null, unit_factor, expected_decision_id };
  let r;
  try {
    r = await api("/api/v1/decisions", { json: body });
  } catch (err) {
    if (err.status === 409) { loadReview(); return; }
    if (!String(err.message).includes("unit_factor")) throw err;
    const v = prompt(`${err.message}\nКоэффициент:`);
    if (!v) return;
    body.unit_factor = parseFloat(v.replace(",", "."));
    r = await api("/api/v1/decisions", { json: body });
  }
  toast(`Решение №${r.decision.id} сохранено`);
  const el = $(`#it-${importId}-${rowNo}`);
  if (el) el.remove();
  health();
  if ($("#results").classList.contains("active")) loadResults();
}
async function chooseOther(importId, rowNo) {
  const q = prompt("Поиск по наименованию, коду или БИН в справочнике:");
  if (!q) return;
  const row = await api(`/api/v1/imports/${importId}/results/${rowNo}`);
  const imp = await api(`/api/v1/imports/${importId}`);
  const found = await api(`/api/v1/reference/${imp.entity_type}?limit=20&q=${encodeURIComponent(q)}`);
  if (!found.records.length) { toast("Ничего не найдено", true); return; }
  const list = found.records.map((r, i) => `${i + 1}. ${r.name} [${r.id}]`).join("\n");
  const n = parseInt(prompt(`Номер записи:\n${list}`) || "", 10);
  if (!n || n < 1 || n > found.records.length) return;
  decide(importId, rowNo, "choose", found.records[n - 1].id);
}

// ---- results
async function loadImports() {
  const imps = await api("/api/v1/imports?limit=100");
  const sel = $("#resImport");
  const cur = sel.value;
  sel.innerHTML = imps.map((i) => `<option value="${i.import_id}">№${i.import_id} · ${ET[i.entity_type]} · ${esc(i.source)} · ${esc(i.filename)} · ${i.created_at.slice(0, 16).replace("T", " ")}</option>`).join("");
  if (cur) sel.value = cur;
  if (imps.length) loadResults();
}
window.openImport = async (id) => { $$("nav button").find((b) => b.dataset.tab === "results").click(); setTimeout(() => { $("#resImport").value = id; loadResults(); }, 300); };
async function loadResults() {
  const id = $("#resImport").value;
  if (!id) return;
  const st = $("#resStatus").value;
  const imp = await api(`/api/v1/imports/${id}`);
  $("#resSummary").innerHTML = summaryHtml(Object.assign({}, imp, { stats: Object.assign({}, imp.current, { by_origin: imp.stats.by_origin }) }));
  $("#resCsv").href = `/api/v1/imports/${id}/results?format=csv${st ? "&status=" + st : ""}`;
  $("#resXlsx").href = `/api/v1/imports/${id}/results?format=xlsx${st ? "&status=" + st : ""}`;
  const rows = await api(`/api/v1/imports/${id}/results?limit=2000${st ? "&status=" + st : ""}`);
  $("#resTable").innerHTML = `<table><tr><th>#</th><th>Входящая запись</th><th>Статус</th><th>Оценка</th><th>Сопоставлено с / лучший кандидат</th><th>Пересчёт</th><th>Объяснение</th></tr>${rows.map((r) => {
    const b = r.candidates[0] || {};
    return `<tr><td>${r.row_no}</td><td>${esc(r.incoming.name)}${recLine(r.incoming)}</td>
      <td><span class="st ${r.status}">${ST[r.status]}</span><div class="kv">${ORIGIN[r.origin] || r.origin}</div></td><td>${r.score.toFixed(2)}</td>
      <td>${esc((b.record || {}).name || "")}${recLine(b.record)}</td><td>${r.unit_factor != null && r.unit_factor !== 1 ? "×" + r.unit_factor : ""}</td>
      <td>${explHtml((b.explanation || []).slice(0, 6))}<div class="kv">${esc(r.reasons.join("; "))}</div></td></tr>`;
  }).join("")}</table>`;
}
$("#resReload").addEventListener("click", loadResults);
$("#resImport").addEventListener("change", loadResults);
$("#resStatus").addEventListener("change", loadResults);
$("#resConfirm").addEventListener("click", async () => {
  if (!needUser()) return;
  const id = $("#resImport").value;
  if (!id || !confirm("Подтвердить все автоматические сопоставления этой загрузки? Решения сохранятся и попадут в журнал.")) return;
  const r = await api(`/api/v1/imports/${id}/confirm-auto`, { method: "POST" });
  toast(`Подтверждено: ${r.confirmed}`);
  loadResults();
});

// ---- decisions
async function loadDecisions() {
  const a = $("#decActive").value;
  const ds = await api(`/api/v1/decisions?limit=500${a ? "&active=" + a : ""}`);
  const A = { confirm: "подтверждено", choose: "выбрана другая запись", reject: "отклонено — новая" };
  $("#decTable").innerHTML = ds.length ? `<table><tr><th>№</th><th>Когда</th><th>Кто</th><th>Справочник</th><th>Входящая запись</th><th>Решение</th><th>Запись STAITER</th><th></th></tr>${ds.map((d) =>
    `<tr><td>${d.id}</td><td>${localTime(d.created_at)}</td><td>${esc(d.created_by)}</td><td>${ET[d.entity_type]}</td>
     <td>${esc(d.incoming.name)}</td><td>${A[d.action]}${d.unit_factor ? ` (×${d.unit_factor})` : ""}${d.comment ? `<div class="kv">${esc(d.comment)}</div>` : ""}</td><td>${esc(d.target_id || d.rejected_id || "")}</td>
     <td>${d.active ? `<button class="danger" onclick="revoke(${d.id})">Отменить</button>` : `<span class="kv">отменено ${esc(d.revoked_by)}<br>${localTime(d.revoked_at)}</span>`}</td></tr>`).join("")}</table>` : `<p class="muted">Решений пока нет.</p>`;
}
window.revoke = async (id) => {
  if (!needUser()) return;
  const c = prompt("Причина отмены (необязательно):", "");
  if (c === null) return;
  await api(`/api/v1/decisions/${id}/revoke`, { json: { comment: c || null } });
  toast(`Решение №${id} отменено — запись вернулась на ручную проверку`);
  loadDecisions(); health();
};
$("#decReload").addEventListener("click", loadDecisions);
$("#decActive").addEventListener("change", loadDecisions);

// ---- settings
async function loadSettings() {
  const t = await api("/api/v1/settings/thresholds");
  $("#thForm").lower.value = t.lower; $("#thForm").upper.value = t.upper;
  loadDict();
}
$("#thForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!needUser()) return;
  const t = await api("/api/v1/settings/thresholds", { method: "PUT", json: { lower: +e.target.lower.value, upper: +e.target.upper.value } });
  toast(`Пороги сохранены: ${t.lower} / ${t.upper}. Действуют для следующих загрузок.`);
});
$("#normForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await api(`/api/v1/normalize?text=${encodeURIComponent(e.target.text.value)}`);
  $("#normOut").textContent = `нормализовано: ${r.normalized}\nязык: ${r.language}\nатрибуты: ${JSON.stringify(r.attributes)}\nтранслитерация: ${r.skeleton}`;
});
$("#convForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await api(`/api/v1/units/convert?from=${encodeURIComponent(e.target.from.value)}&to=${encodeURIComponent(e.target.to.value)}`);
  $("#convOut").textContent = r.detail;
});
async function loadDict() {
  const kind = $("#dictForm").kind.value;
  const d = await api(`/api/v1/dictionaries/${kind}`);
  const user = Object.entries(d.user_entries);
  $("#dictOut").innerHTML = `<p class="kv">Базовый словарь: ${d.base_count} записей. Добавлено сотрудниками: ${user.length}.</p>` +
    (user.length ? `<table><tr><th>Ключ</th><th>Значение</th><th></th></tr>${user.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td><td><button class="danger" data-act="delDict" data-kind="${esc(kind)}" data-key="${esc(k)}">×</button></td></tr>`).join("")}</table>` : "");
}
$("#dictForm").kind.addEventListener("change", loadDict);
$("#dictForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!needUser()) return;
  const f = e.target;
  await api(`/api/v1/dictionaries/${f.kind.value}`, { json: { entries: { [f.key.value]: f.value.value } } });
  toast("Словарь пополнен; действует для следующих загрузок");
  f.key.value = ""; f.value.value = "";
  loadDict();
});
window.delDict = async (kind, key) => {
  if (!needUser()) return;
  await api(`/api/v1/dictionaries/${kind}/${encodeURIComponent(key)}`, { method: "DELETE" });
  loadDict();
};

// ---- audit
async function loadAudit() {
  const rows = await api("/api/v1/audit?limit=300");
  const A = { "decision.confirm": "подтверждение", "decision.choose": "выбор записи", "decision.reject": "отклонение", "decision.revoke": "отмена решения",
    "import.run": "загрузка", "reference.load": "справочник", "dictionary.add": "словарь +", "dictionary.delete": "словарь −", "settings.thresholds": "пороги" };
  $("#auTable").innerHTML = `<table><tr><th>Когда</th><th>Кто</th><th>Действие</th><th>Справочник</th><th>Объект</th><th>Подробности</th></tr>${rows.map((r) =>
    `<tr><td>${localTime(r.ts)}</td><td>${esc(r.user)}</td><td>${A[r.action] || esc(r.action)}</td><td>${ET[r.entity_type] || ""}</td><td>${esc(r.object || "")}</td><td class="kv">${esc(auditDetails(r))}</td></tr>`).join("")}</table>`;
}
function auditDetails(r) {
  const d = r.details || {};
  if (r.action.startsWith("decision.") && r.action !== "decision.revoke") return `«${d.incoming_name}» → ${d.target_id || "новая"}${d.comment ? "; " + d.comment : ""}`;
  if (r.action === "decision.revoke") return `решение №${r.object}${d.comment ? ": " + d.comment : ""}`;
  if (r.action === "import.run") return `${d.filename || ""}: ${d.n} записей, сопоставлено ${d.stats.match}, проверка ${d.stats.review}, новые ${d.stats.new}`;
  return JSON.stringify(d).slice(0, 200);
}
$("#auReload").addEventListener("click", loadAudit);

health();

// Buttons that carry data values (record ids, dictionary keys) use data-* attributes, never inline JavaScript.
document.addEventListener("click", (e) => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  if (b.dataset.act === "decide") decide(Number(b.dataset.imp), Number(b.dataset.row), b.dataset.action, b.dataset.target);
  else if (b.dataset.act === "delDict") delDict(b.dataset.kind, b.dataset.key);
});
