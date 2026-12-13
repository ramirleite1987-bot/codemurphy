"use strict";
// CodeMurphy panel. Every value from the server is written as text, never as HTML.

const PROVIDERS = ["openai-compatible", "anthropic", "openrouter", "cline"];
const KEY_BY_PROVIDER = { "openai-compatible": "OPENAI_API_KEY", anthropic: "ANTHROPIC_API_KEY",
  openrouter: "OPENROUTER_API_KEY", cline: "CLINE_API_KEY" };
const KEY_ENVS = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "CLINE_API_KEY", "GEMINI_API_KEY",
  "CODEMURPHY_MODEL_API_KEY"];
const EFFORTS = ["", "none", "minimal", "low", "medium", "high"];
const $ = (id) => document.getElementById(id);
const state = { info: null, repo: null, config: null, loaded: null };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined) node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

function status(id, text, kind = "") {
  const node = $(id);
  node.textContent = text;
  node.className = "status" + (kind ? " " + kind : "");
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-CodeMurphy-Panel": "1" },
  };
  const reply = await fetch(path, options);
  const data = await reply.json().catch(() => ({ error: `HTTP ${reply.status}` }));
  if (!reply.ok) throw new Error(data.error || `HTTP ${reply.status}`);
  return data;
}

// --- Metrics --------------------------------------------------------------------------------

const fmt = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 2 });
const usd = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "USD", maximumFractionDigits: 4 });

function number(value, suffix = "") {
  return value === null || value === undefined || value === "" ? "—" : fmt.format(Number(value)) + suffix;
}

const publication = new Map([
  ["APPROVE", "Aprovado"], ["REQUEST_CHANGES", "Alterações solicitadas"],
  ["posted", "Publicada"], ["already-posted", "Já publicada"], ["withheld", "Suspensa"],
  ["skipped", "Ignorada"], ["failed", "Falhou"], ["none", "Sem publicação"],
]);

function cellText(column, value) {
  if (value == null) return "—";
  if (column === "publication") return publication.get(value) || value;
  if (column === "timestamp") return String(value).replace("T", " ");
  return String(value).slice(0, 40);
}

function table(result, labels = {}) {
  if (!result || !result.rows.length) return el("p", { class: "status" }, "Sem dados no período.");
  const numeric = result.columns.map((_, i) => result.rows.every((row) => row[i] === null || typeof row[i] === "number"));
  return el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, result.columns.map((c, i) => el("th", { class: numeric[i] ? "num" : "" }, labels[c] || c)))),
    el("tbody", {}, result.rows.map((row) => el("tr", {}, row.map((cell, i) => el("td", { class: numeric[i] ? "num" : "" },
      numeric[i] ? number(cell) : cellText(result.columns[i], cell))))))));
}

function chart(result) {
  const box = $("daily-chart");
  box.replaceChildren();
  if (!result || !result.rows.length) { box.append(el("p", { class: "status" }, "Sem dados no período.")); return; }
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const rows = result.rows;
  const max = Math.max(1, ...rows.map((r) => Number(r[1]) || 0));
  const width = 1000, height = 180, pad = 18, step = width / rows.length;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Revisões por dia");
  rows.forEach((row, i) => {
    const h = ((Number(row[1]) || 0) / max) * (height - pad * 2);
    const rect = document.createElementNS(ns, "rect");
    rect.setAttribute("class", "bar");
    rect.setAttribute("x", i * step + step * 0.15);
    rect.setAttribute("y", height - pad - h);
    rect.setAttribute("width", step * 0.7);
    rect.setAttribute("height", h);
    const title = document.createElementNS(ns, "title");
    title.textContent = `${row[0]}: ${row[1]} revisões, ${number(row[2])} s em média, ${usd.format(row[3] || 0)}`;
    rect.append(title);
    svg.append(rect);
    if (rows.length <= 31 || i % Math.ceil(rows.length / 15) === 0) {
      const label = document.createElementNS(ns, "text");
      label.setAttribute("x", i * step + step / 2);
      label.setAttribute("y", height - 4);
      label.setAttribute("text-anchor", "middle");
      label.textContent = String(row[0]).slice(5);
      svg.append(label);
    }
  });
  box.append(svg);
}

let metricsRequest = 0;
async function loadMetrics() {
  if (!state.info.metrics) {
    status("m-status", "PostHog não configurado no painel: defina posthog.project_id e a credencial posthog-key.", "error");
    return;
  }
  status("m-status", "Carregando…");
  const request = ++metricsRequest;
  for (const id of ["kpis", "daily-chart", "models-table", "recent-table"]) $(id).replaceChildren();
  const params = new URLSearchParams({ days: $("m-days").value });
  if ($("m-repo").value) params.set("repo", $("m-repo").value);
  try {
    const data = await api("/api/metrics?" + params);
    if (request !== metricsRequest) return;
    const [s] = data.summary.rows;
    const col = (name) => (s ? s[data.summary.columns.indexOf(name)] : null);
    const confirmed = col("checked") > 0 && col("confirmed") != null
      ? `${number(col("confirmed"))} / ${number(col("checked"))}` : "—";
    const cards = col("runs") > 0 ? [
      ["Revisões", number(col("runs"))], ["Incompletas", number(col("incomplete_pct"), "%")],
      ["Linhas preparadas", number(col("prepared_pct"), "%")], ["Achados", number(col("findings"))],
      ["Confirmados / verificados", confirmed],
      ["Duração p50", number(col("p50_seconds"), " s")], ["Duração p90", number(col("p90_seconds"), " s")],
      ["Duração p95", number(col("p95_seconds"), " s")], ["Tokens", number(col("tokens"))],
      ["Custo estimado", col("usd") == null ? "—" : usd.format(col("usd"))],
    ] : [];
    $("kpis").replaceChildren(...cards.map(([label, value]) =>
      el("div", { class: "kpi" }, el("b", {}, value), el("span", {}, label))));
    chart(data.daily);
    $("models-table").replaceChildren(table(data.models, { model: "Modelo", role: "Função", runs: "Execuções",
      failure_pct: "Falhas %", p50_seconds: "p50 s", p90_seconds: "p90 s", p95_seconds: "p95 s",
      input_tokens: "Tokens entrada", output_tokens: "Tokens saída", usd: "USD", findings: "Achados" }));
    $("recent-table").replaceChildren(table(data.recent, { timestamp: "Data", repo: "Repositório", pr: "PR",
      publication: "Publicação", model: "Modelo", incremental: "Incremental", seconds: "s", batches: "Lotes",
      usd: "USD", findings: "Achados", outcome: "Resultado" }));
    status("m-status", `Atualizado às ${new Date().toLocaleTimeString("pt-BR")}.`);
  } catch (error) {
    if (request !== metricsRequest) return;
    status("m-status", error.message, "error");
  }
}

// --- Model settings -------------------------------------------------------------------------

function options(select, values, current, labels = {}) {
  select.replaceChildren(...values.map((v) => el("option", { value: v, selected: v === current }, labels[v] ?? v)));
}

function field(label, input) {
  return el("label", {}, label, input);
}

function modelCard(model, index) {
  const models = state.config.models;
  const set = (key, value) => {
    if (value === "" || value === null || Number.isNaN(value)) delete model[key]; else model[key] = value;
    sync(false);
  };
  const provider = el("select", { onchange: (e) => {
    set("provider", e.target.value);
    set("api_key_env", KEY_BY_PROVIDER[e.target.value]);
    if (e.target.value === "anthropic") { delete model.reasoning_effort; delete model.json_mode; delete model.json_schema; }
    render();
  } });
  options(provider, PROVIDERS, model.provider || "openai-compatible");
  const keyEnv = el("select", { onchange: (e) => set("api_key_env", e.target.value) });
  options(keyEnv, KEY_ENVS, model.api_key_env || KEY_BY_PROVIDER[model.provider || "openai-compatible"]);
  const effort = el("select", { disabled: model.provider === "anthropic",
    onchange: (e) => set("reasoning_effort", e.target.value) });
  options(effort, EFFORTS, model.reasoning_effort || "", { "": "padrão" });
  const num = (key, attrs) => el("input", { type: "number", value: model[key] ?? "", ...attrs,
    oninput: (e) => set(key, e.target.value === "" ? "" : Number(e.target.value)) });
  return el("div", { class: "model" },
    field("ID", el("input", { type: "text", value: model.id || "", maxlength: 64, onchange: (e) => {
      const old = model.id;
      model.id = e.target.value.trim();
      if (state.config.primary === old) state.config.primary = model.id;
      if (state.config.review?.verify_with === old) state.config.review.verify_with = model.id;
      sync();
    } })),
    field("Provedor", provider),
    field("Modelo", el("input", { type: "text", value: model.model || "", maxlength: 180,
      onchange: (e) => set("model", e.target.value.trim()) })),
    field("Variável da chave", keyEnv),
    field("Raciocínio", effort),
    field("Máx. tokens de saída", num("max_output_tokens", { min: 256, max: 128000, step: 256 })),
    field("US$/M entrada", num("input_usd_per_million", { min: 0, step: "0.01" })),
    field("US$/M saída", num("output_usd_per_million", { min: 0, step: "0.01" })),
    el("button", { type: "button", disabled: models.length <= 1, onclick: () => {
      models.splice(index, 1);
      if (!models.some((m) => m.id === state.config.primary)) state.config.primary = models[0]?.id;
      if (state.config.review && !models.some((m) => m.id === state.config.review.verify_with)) delete state.config.review.verify_with;
      sync();
    } }, "Remover"));
}

const RUNNER_LABELS = { "": "padrão do workflow", github: "GitHub (ubuntu-latest)",
  vps: "VPS (runners compartilhados)", "vps-review": "VPS (vaga dedicada à revisão)" };

function renderSecrets() {
  const entries = Object.entries(state.secrets || {});
  $("secrets").replaceChildren(...entries.map(([name, ok]) => el("div", { class: `secret ${ok === true ? "ok" : ok === false ? "error" : ""}` },
    el("code", {}, name), ": ",
    ok === true ? "cadastrada nos secrets do repositório."
      : ok === false ? "falta cadastrar em Settings > Secrets and variables > Actions. Sem ela, a revisão com modelo é pulada."
        : "não consegui conferir (o token do painel precisa da permissão Secrets: read).")));
}

const APPROVAL_DEFAULTS = { min_score: 80, penalties: { low: 2, medium: 10, high: 30, critical: 100 },
  require_addressed: true, human_threads: true, check_threads: true, require_verifier: true };
const SEVERITY_KEYS = ["low", "medium", "high", "critical"];
const APPROVAL_FLAGS = { "ap-addressed": "require_addressed", "ap-human": "human_threads",
  "ap-check": "check_threads", "ap-verifier": "require_verifier" };

function approvalValue(policy, key) {
  return policy[key] ?? APPROVAL_DEFAULTS[key];
}

function penalty(policy, severity) {
  return (policy.penalties || {})[severity] ?? APPROVAL_DEFAULTS.penalties[severity];
}

function approvalPreview(policy) {
  const min = approvalValue(policy, "min_score");
  const parts = ["medium", "high"].map((severity) => {
    const score = Math.max(0, 100 - penalty(policy, severity));
    return `1 achado ${severity} → ${score} (${score >= min ? "aprova" : "solicita alterações"})`;
  });
  return `Exemplos: sem achados → 100; ${parts.join("; ")}.`;
}

function renderIdentity() {
  const identity = state.identity || {};
  const ready = identity.private_key === true && identity.client_id === true;
  const unknown = identity.private_key == null || identity.client_id == null;
  const text = ready ? "Revisões publicadas como codemurphy[bot] (GitHub App configurado neste repositório)."
    : unknown ? "Não consegui conferir o GitHub App (o token do painel precisa de Secrets e Variables: read)."
      : "GitHub App não configurado: as revisões aparecem como github-actions[bot] e o veredito formal não é publicado. "
        + "Cadastre o segredo CODEMURPHY_APP_PRIVATE_KEY e a variável CODEMURPHY_APP_CLIENT_ID (docs/github-app.md).";
  $("identity").replaceChildren(el("div", { class: `secret ${ready ? "ok" : unknown ? "" : "error"}` }, text));
}

function renderApproval(config) {
  const workflow = config.workflow && typeof config.workflow === "object" ? config.workflow : {};
  $("wf-publish").checked = workflow.publish === true;
  $("wf-mode").value = workflow.review_mode || "comment";
  const policy = config.review.approval && typeof config.review.approval === "object" ? config.review.approval : null;
  $("ap-on").checked = !!policy;
  $("approval").hidden = !policy;
  if (!policy) return;
  $("ap-min").value = approvalValue(policy, "min_score");
  for (const severity of SEVERITY_KEYS) $(`ap-${severity}`).value = penalty(policy, severity);
  for (const [id, key] of Object.entries(APPROVAL_FLAGS)) $(id).checked = approvalValue(policy, key);
  $("ap-preview").textContent = approvalPreview(policy);
}

function render() {
  const config = state.config;
  config.models = Array.isArray(config.models) ? config.models : [];
  config.review = config.review && typeof config.review === "object" ? config.review : {};
  const workflow = config.workflow && typeof config.workflow === "object" ? config.workflow : {};
  $("wf-review").checked = workflow.review !== false;
  options($("wf-runner"), ["", ...(state.info?.runners || Object.keys(RUNNER_LABELS).filter(Boolean))],
    workflow.runner || "", RUNNER_LABELS);
  renderSecrets();
  renderIdentity();
  renderApproval(config);
  $("models").replaceChildren(...config.models.map(modelCard));
  const ids = config.models.map((m) => m.id);
  options($("primary"), ids, config.primary || ids[0]);
  options($("verify"), ["", ...ids.filter((id) => id !== (config.primary || ids[0]))], config.review.verify_with || "",
    { "": "nenhum" });
  $("min-severity").value = config.review.min_severity || "medium";
  $("min-confidence").value = config.review.min_confidence ?? 0.7;
  $("max-comments").value = config.review.max_comments ?? 12;
  $("language").value = config.review.language || "";
  $("raw").value = JSON.stringify(config, null, 2);
}

function sync(rerender = true) {
  if (rerender) render(); else $("raw").value = JSON.stringify(state.config, null, 2);
  status("result", "");
}

function setWorkflow(key, value) {
  const workflow = state.config.workflow && typeof state.config.workflow === "object" ? state.config.workflow : {};
  if (value === undefined) delete workflow[key]; else workflow[key] = value;
  if (Object.keys(workflow).length) state.config.workflow = workflow; else delete state.config.workflow;
  sync(false);
}

function setApproval(update) {
  const review = state.config.review;
  const policy = review.approval && typeof review.approval === "object" ? review.approval : {};
  update(policy);
  if (policy.penalties && !Object.keys(policy.penalties).length) delete policy.penalties;
  review.approval = policy;
  $("ap-preview").textContent = approvalPreview(policy);
  sync(false);
}

function bindApprovalFields() {
  $("wf-publish").addEventListener("change", (e) => setWorkflow("publish", e.target.checked || undefined));
  $("wf-mode").addEventListener("change", (e) =>
    setWorkflow("review_mode", e.target.value === "comment" ? undefined : e.target.value));
  $("ap-on").addEventListener("change", (e) => {
    if (e.target.checked) state.config.review.approval = { min_score: APPROVAL_DEFAULTS.min_score };
    else delete state.config.review.approval;
    sync();
  });
  $("ap-min").addEventListener("input", (e) => setApproval((p) => {
    if (e.target.value === "") delete p.min_score; else p.min_score = Number(e.target.value);
  }));
  for (const severity of SEVERITY_KEYS) {
    $(`ap-${severity}`).addEventListener("input", (e) => setApproval((p) => {
      p.penalties = p.penalties || {};
      if (e.target.value === "") delete p.penalties[severity]; else p.penalties[severity] = Number(e.target.value);
    }));
  }
  for (const [id, key] of Object.entries(APPROVAL_FLAGS)) {
    $(id).addEventListener("change", (e) => setApproval((p) => {
      if (e.target.checked === APPROVAL_DEFAULTS[key]) delete p[key]; else p[key] = e.target.checked;
    }));
  }
}

function bindReviewFields() {
  bindApprovalFields();
  $("wf-review").addEventListener("change", (e) => setWorkflow("review", e.target.checked));
  $("wf-runner").addEventListener("change", (e) => setWorkflow("runner", e.target.value || undefined));
  $("primary").addEventListener("change", (e) => { state.config.primary = e.target.value; sync(); });
  $("verify").addEventListener("change", (e) => {
    if (e.target.value) state.config.review.verify_with = e.target.value; else delete state.config.review.verify_with;
    sync(false);
  });
  $("min-severity").addEventListener("change", (e) => { state.config.review.min_severity = e.target.value; sync(false); });
  const numeric = (id, key) => $(id).addEventListener("input", (e) => {
    if (e.target.value === "") delete state.config.review[key]; else state.config.review[key] = Number(e.target.value);
    sync(false);
  });
  numeric("min-confidence", "min_confidence");
  numeric("max-comments", "max_comments");
  $("language").addEventListener("change", (e) => {
    if (e.target.value.trim()) state.config.review.language = e.target.value.trim(); else delete state.config.review.language;
    sync(false);
  });
  $("apply-raw").addEventListener("click", () => {
    try {
      const value = JSON.parse($("raw").value);
      if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("O JSON precisa ser um objeto");
      state.config = value;
      render();
      status("result", "JSON aplicado. Valide antes de abrir o PR.", "ok");
    } catch (error) {
      status("result", error.message, "error");
    }
  });
  $("add-model").addEventListener("click", () => {
    const n = state.config.models.length + 1;
    state.config.models.push({ id: `model-${n}`, provider: "openai-compatible", model: "",
      api_key_env: "OPENAI_API_KEY", max_output_tokens: 4000 });
    if (!state.config.primary) state.config.primary = state.config.models[0].id;
    sync();
  });
  $("validate").addEventListener("click", async () => {
    try {
      await api("/api/validate", { config: state.config });
      status("result", "Configuração válida.", "ok");
    } catch (error) {
      status("result", error.message, "error");
    }
  });
  $("propose").addEventListener("click", async () => {
    $("propose").disabled = true;
    status("result", "Abrindo o PR…");
    try {
      const pr = await api("/api/propose", { repo: state.repo, config: state.config, summary: $("summary").value });
      const result = $("result");
      result.className = "status ok";
      result.replaceChildren("PR aberto: ", el("a", { href: pr.url, target: "_blank", rel: "noopener noreferrer" },
        `#${pr.number}`), ". A mudança vale depois do merge.");
      loadConfig(false);
    } catch (error) {
      status("result", error.message, "error");
    } finally {
      $("propose").disabled = false;
    }
  });
}

async function loadConfig(clearResult = true) {
  state.repo = $("c-repo").value;
  status("c-status", "Carregando…");
  if (clearResult) status("result", "");
  try {
    const data = await api("/api/config?" + new URLSearchParams({ repo: state.repo }));
    $("pending").replaceChildren(...data.pending.map((p) => el("div", { class: "pending" }, "PR aberto pelo painel: ",
      el("a", { href: p.url, target: "_blank", rel: "noopener noreferrer" }, `#${p.number} ${p.title}`))));
    if (data.error) throw new Error(data.error);
    state.secrets = data.secrets || {};
    state.identity = data.identity || {};
    state.config = data.config || { models: [], review: {} };
    state.loaded = JSON.stringify(state.config);
    render();
    $("editor").hidden = false;
    status("c-status", data.config ? `${data.path} na branch ${data.branch}.`
      : `${data.path} ainda não existe na branch ${data.branch}: o PR vai criá-lo.`);
  } catch (error) {
    $("editor").hidden = true;
    status("c-status", error.message, "error");
  }
}

// --- Start ----------------------------------------------------------------------------------

function showTab(name) {
  for (const button of document.querySelectorAll("nav button")) button.classList.toggle("active", button.dataset.tab === name);
  $("tab-metrics").hidden = name !== "metrics";
  $("tab-models").hidden = name !== "models";
  if (name === "models" && !state.config) loadConfig();
}

async function start() {
  try {
    state.info = await api("/api/state");
  } catch (error) {
    status("m-status", error.message, "error");
    return;
  }
  for (const repo of state.info.repos) {
    $("m-repo").append(el("option", { value: repo }, repo));
    $("c-repo").append(el("option", { value: repo }, repo));
  }
  if (state.info.dashboard_url) {
    $("dashboard-link").href = state.info.dashboard_url;
    $("dashboard-link").hidden = false;
  }
  for (const button of document.querySelectorAll("nav button")) button.addEventListener("click", () => showTab(button.dataset.tab));
  $("m-refresh").addEventListener("click", loadMetrics);
  $("m-days").addEventListener("change", loadMetrics);
  $("m-repo").addEventListener("change", loadMetrics);
  $("c-repo").addEventListener("change", () => loadConfig());
  $("c-reload").addEventListener("click", () => loadConfig());
  bindReviewFields();
  if (!state.info.github) status("c-status", "O painel não tem token do GitHub: a edição de modelos fica indisponível.", "error");
  loadMetrics();
}

document.addEventListener("DOMContentLoaded", start);
