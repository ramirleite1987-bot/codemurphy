"use strict";
// CodeMurphy panel. Every value from the server is written as text, never as HTML.

const PROVIDERS = ["openai-compatible", "anthropic", "openrouter", "cline", "opencode-go"];
const KEY_BY_PROVIDER = { "openai-compatible": "OPENAI_API_KEY", anthropic: "ANTHROPIC_API_KEY",
  openrouter: "OPENROUTER_API_KEY", cline: "CLINE_API_KEY", "opencode-go": "OPENCODE_API_KEY" };
const PROVIDER_LABELS = { "openai-compatible": "OpenAI", anthropic: "Anthropic", openrouter: "OpenRouter", cline: "Cline",
  "opencode-go": "OpenCode Go" };
const KEY_ENVS = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "CLINE_API_KEY", "OPENCODE_API_KEY",
  "GEMINI_API_KEY",
  "CODEMURPHY_MODEL_API_KEY"];
const EFFORTS = ["", "none", "minimal", "low", "medium", "high"];
const $ = (id) => document.getElementById(id);
const state = { info: null, repo: null, config: null, loaded: null, secrets: {}, checking: new Set(), keyNotes: {} };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null && value !== false) node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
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

function empty(...content) {
  return el("p", { class: "empty" }, content);
}

// [label, value] pairs; the value comes first on screen, so the label is read as its unit.
function factList(cells) {
  return cells.map(([label, value]) => el("div", {}, el("dt", {}, label), el("dd", {}, value)));
}

// The period and repository chosen at the top apply to Visão geral, Execuções and Erros.
function period() {
  const params = new URLSearchParams({ days: $("m-days").value });
  if ($("m-repo").value) params.set("repo", $("m-repo").value);
  return params;
}

// --- Metrics --------------------------------------------------------------------------------

const fmt = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 2 });
const usd = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "USD", maximumFractionDigits: 4 });

function number(value, suffix = "") {
  return value === null || value === undefined || value === "" ? "—" : fmt.format(Number(value)) + suffix;
}

function table(result, labels = {}, formats = {}) {
  if (!result || !result.rows.length) return empty("Sem dados no período.");
  const numeric = result.columns.map((_, i) => result.rows.every((row) => row[i] === null || typeof row[i] === "number"));
  const text = (cell, i) => {
    const format = formats[result.columns[i]];
    if (cell == null) return "—";
    return format ? format(cell) : numeric[i] ? number(cell) : String(cell).slice(0, 60);
  };
  return el("div", { class: "scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, result.columns.map((c, i) => el("th", { class: numeric[i] ? "num" : "" }, labels[c] || c)))),
    el("tbody", {}, result.rows.map((row) => el("tr", {}, row.map((cell, i) => el("td", { class: numeric[i] ? "num" : "" }, text(cell, i))))))));
}

const ROLES = { primary: "Principal", verifier: "Verificador" };

// The run history (GitHub) and the telemetry (PostHog) arrive apart; the four places exist from the start, so nothing jumps.
const facts = { "duração mediana": "—", achados: "—", "confirmados pelo verificador": "—", "custo estimado": "—" };

function showFacts(changes) {
  Object.assign(facts, changes);
  $("facts").replaceChildren(...factList(Object.entries(facts)));
}

let metricsRequest = 0;
async function loadMetrics() {
  const request = ++metricsRequest;
  showFacts({ achados: "—", "confirmados pelo verificador": "—", "custo estimado": "—" });
  $("m-more").replaceChildren();
  $("models-table").replaceChildren();
  status("m-status", "");
  if (!state.info.metrics) {
    status("m-status", "Achados e custo dependem do PostHog, que não está configurado neste painel (posthog.project_id e a credencial posthog-key).");
    return;
  }
  try {
    const data = await api("/api/metrics?" + period());
    if (request !== metricsRequest) return;
    const [s] = data.summary.rows;
    const col = (name) => (s ? s[data.summary.columns.indexOf(name)] : null);
    if (!(col("runs") > 0)) {
      status("m-status", "Nenhuma métrica chegou ao PostHog no período. Custo e achados aparecem quando o workflow do repositório "
        + "recebe posthog-api-key (aba Instalar).");
      return;
    }
    showFacts({ achados: number(col("findings")),
      "confirmados pelo verificador": col("checked") > 0 && col("confirmed") != null
        ? `${number(col("confirmed"))} de ${number(col("checked"))}` : "—",
      "custo estimado": col("usd") == null ? "—" : usd.format(col("usd")) });
    $("m-more").replaceChildren(el("details", {}, el("summary", {}, "Cobertura, tempo e tokens das revisões"),
      el("dl", { class: "facts" }, factList([
        ["revisões", number(col("runs"))], ["incompletas", number(col("incomplete_pct"), "%")],
        ["linhas preparadas", number(col("prepared_pct"), "%")], ["tokens", number(col("tokens"))],
        ["duração p50", duration(col("p50_seconds"))], ["duração p90", duration(col("p90_seconds"))],
        ["duração p95", duration(col("p95_seconds"))]]))));
    const percent = (value) => number(value, "%");
    $("models-table").replaceChildren(el("h2", {}, "Por modelo"), table(data.models, { model: "Modelo", role: "Função",
      runs: "Execuções", failure_pct: "Falhas", p50_seconds: "Tempo p50", p90_seconds: "Tempo p90", p95_seconds: "Tempo p95",
      input_tokens: "Tokens de entrada", output_tokens: "Tokens de saída", usd: "Custo", findings: "Achados" },
    { role: (role) => ROLES[role] || role, failure_pct: percent, p50_seconds: duration, p90_seconds: duration, p95_seconds: duration,
      usd: (value) => usd.format(value) }));
  } catch (error) {
    if (request === metricsRequest) status("m-status", error.message, "error");
  }
}

// --- Model settings -------------------------------------------------------------------------

function options(select, values, current, labels = {}) {
  select.replaceChildren(...values.map((v) => el("option", { value: v, selected: v === current }, labels[v] ?? v)));
}

function field(label, input, title) {
  return el("label", { title }, el("span", {}, label), input);
}

// Providers whose current models the panel can list. The text field stays as the fallback and holds the value.
const CATALOGS = ["opencode-go"];

function modelLabel(m) {
  const notes = [m.name === m.id ? null : m.id, m.context ? `${fmt.format(Math.round(m.context / 1000))} mil de contexto` : null,
    m.zdr === true ? "sem retenção" : m.zdr === false ? "guarda dados" : null, m.training ? "usa dados para treino" : null,
    m.free ? "grátis: pode recusar fora do OpenCode" : null];
  return [m.name, ...notes.filter(Boolean)].join(", ");
}

// The page asks again after five minutes, or at once when a key is typed or the last answer was an error.
const catalogCache = new Map();

function readCatalog(provider, key) {
  const cached = catalogCache.get(provider);
  if (!key && cached && Date.now() - cached.at < 300000) return cached.models;
  const models = api("/api/models", { provider, key }).then((data) => {
    if (!data.models.length) throw new Error("A lista de modelos veio vazia");
    return data.models;
  });
  if (!key) {
    catalogCache.set(provider, { at: Date.now(), models });
    models.catch(() => catalogCache.delete(provider));
  }
  return models;
}

async function attachCatalog(input, provider, key = "") {
  const box = input.parentNode;
  box.querySelectorAll(".catalog").forEach((node) => node.remove());
  input.hidden = false;
  if (!CATALOGS.includes(provider)) return;
  const hint = el("span", { class: "catalog", role: "status" }, "Buscando os modelos disponíveis…");
  box.append(hint);
  let models;
  try {
    models = await readCatalog(provider, key);
  } catch (error) {
    hint.textContent = `${error.message}. Digite o ID do modelo.`;
    return;
  }
  if (!hint.isConnected) return; // another provider or key was chosen meanwhile
  const current = input.value.trim();
  const listed = models.some((m) => m.id === current);
  const pick = el("select", { class: "catalog", "aria-label": "Modelos disponíveis agora", onchange: (e) => {
    if (e.target.value === "*") {
      input.hidden = false;
      input.focus();
      return;
    }
    input.hidden = true;
    input.value = e.target.value;
    input.dispatchEvent(new Event("input"));
    input.dispatchEvent(new CustomEvent("change", { detail: models.find((m) => m.id === input.value) }));
  } });
  const other = current && !listed ? [current] : [];
  options(pick, [...(current ? [] : [""]), ...other, ...models.map((m) => m.id), "*"], current,
    { ...Object.fromEntries(models.map((m) => [m.id, modelLabel(m)])), "": "Escolha o modelo…",
      ...Object.fromEntries(other.map((id) => [id, `${id} (fora da lista atual)`])), "*": "Digitar outro ID…" });
  input.hidden = true;
  hint.textContent = `${models.length} modelos disponíveis agora`;
  hint.classList.add("ready");
  hint.before(pick);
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
    if (e.target.value === "opencode-go") {
      // Most Go models reason before answering: room for it, as the install wizard does. Another provider's ID is no use.
      delete model.model;
      for (const price of ["input_usd_per_million", "output_usd_per_million", "json_mode", "json_schema", "base_url",
        "token_parameter"]) delete model[price];
      model.max_output_tokens = Math.max(model.max_output_tokens || 0, 32000);
      state.config.review.timeout = Math.max(state.config.review.timeout || 0, 300);
    }
    sync();
  } });
  options(provider, PROVIDERS, model.provider || "openai-compatible", PROVIDER_LABELS);
  const keyEnv = el("select", { onchange: (e) => { set("api_key_env", e.target.value); renderSecrets(); } });
  options(keyEnv, KEY_ENVS, model.api_key_env || KEY_BY_PROVIDER[model.provider || "openai-compatible"]);
  const effort = el("select", { disabled: model.provider === "anthropic",
    onchange: (e) => set("reasoning_effort", e.target.value) });
  options(effort, EFFORTS, model.reasoning_effort || "", { "": "padrão" });
  const num = (key, attrs) => el("input", { type: "number", value: model[key] ?? "", ...attrs,
    oninput: (e) => set(key, e.target.value === "" ? "" : Number(e.target.value)) });
  const name = el("input", { type: "text", value: model.model || "", maxlength: 180, onchange: (e) => {
    set("model", e.target.value.trim());
    const limit = e.detail?.output;
    if (limit && model.max_output_tokens > limit) { model.max_output_tokens = limit; sync(); }
  } });
  const nameField = field("Modelo", name);
  attachCatalog(name, model.provider);
  return el("div", { class: "model" },
    field("ID", el("input", { type: "text", value: model.id || "", maxlength: 64, onchange: (e) => {
      const old = model.id;
      model.id = e.target.value.trim();
      if (state.config.primary === old) state.config.primary = model.id;
      if (state.config.review?.verify_with === old) state.config.review.verify_with = model.id;
      sync();
    } })),
    field("Provedor", provider),
    nameField,
    field("Chave", keyEnv, "Secret do repositório com a chave do provedor"),
    field("Raciocínio", effort),
    field("Máx. tokens", num("max_output_tokens", { min: 256, max: 128000, step: 256 }), "Máximo de tokens de saída por chamada"),
    field("US$ entrada", num("input_usd_per_million", { min: 0, step: "0.01" }), "US$ por milhão de tokens de entrada (opcional)"),
    field("US$ saída", num("output_usd_per_million", { min: 0, step: "0.01" }), "US$ por milhão de tokens de saída (opcional)"),
    el("button", { type: "button", class: "remove", title: "Remover modelo", "aria-label": `Remover modelo ${model.id || ""}`,
      disabled: models.length <= 1, onclick: () => {
      models.splice(index, 1);
      if (!models.some((m) => m.id === state.config.primary)) state.config.primary = models[0]?.id;
      if (state.config.review && !models.some((m) => m.id === state.config.review.verify_with)) delete state.config.review.verify_with;
      sync();
    } }, "✕"));
}

const RUNNER_LABELS = { "": "padrão do workflow", github: "GitHub (ubuntu-latest)",
  vps: "VPS (runners compartilhados)", "vps-review": "VPS (vaga dedicada à revisão)" };

function secretText(ok) {
  return ok === true ? "cadastrada nos secrets do repositório."
    : ok === false ? "falta cadastrar. Sem ela, a revisão com modelo é pulada."
      : ok === undefined ? "conferindo…" : "não consegui conferir (o token do painel precisa da permissão Secrets: read).";
}

async function checkSecret(name) {
  const repo = state.repo;
  state.checking.add(name);
  const found = await api("/api/secret?" + new URLSearchParams({ repo, name })).then((d) => d.secrets[name], () => null);
  if (state.repo !== repo) return;
  state.checking.delete(name);
  state.secrets[name] = found ?? null;
  renderSecrets();
}

async function storeKey(name, input, note, button) {
  const repo = state.repo;
  if (!input.value.trim()) { note.textContent = "Cole a chave."; return; }
  button.disabled = true;
  note.textContent = "Gravando…";
  try {
    const saved = await api("/api/secret", { repo, name, value: input.value });
    input.value = "";
    if (state.repo !== repo) return;
    state.secrets[name] = true;
    state.keyNotes[name] = saved.warning ? `Chave gravada, mas ${saved.warning}.` : "Chave gravada.";
    renderSecrets();
  } catch (error) {
    note.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

function renderSecrets() {
  const names = [...new Set((state.config?.models || []).map((m) => m.api_key_env || KEY_BY_PROVIDER[m.provider || "openai-compatible"]))]
    .filter((name) => KEY_ENVS.includes(name));
  const typed = Object.fromEntries([...document.querySelectorAll("#secrets input")].map((i) => [i.name, i.value]));
  $("secrets").replaceChildren(...names.map((name) => {
    const ok = state.secrets[name];
    if (ok === undefined && !state.checking.has(name)) checkSecret(name);
    const line = el("div", { class: `secret ${ok === true ? "ok" : ok === false ? "error" : ""}` }, el("code", {}, name), ": ", secretText(ok));
    if (!Object.values(KEY_BY_PROVIDER).includes(name)) return line;
    const input = el("input", { type: "password", name, value: typed[name] || "", autocomplete: "off", maxlength: 4000,
      "aria-label": `Chave ${name}`, placeholder: ok === true ? "cole para trocar a chave" : "cole a chave" });
    const note = el("span", { class: "hint", role: "status" }, state.keyNotes[name] || "");
    const button = el("button", { type: "button", onclick: () => storeKey(name, input, note, button) }, "Gravar chave");
    return el("div", { class: "key-row" }, line, el("div", { class: "row" }, input, button, note));
  }));
}

const APPROVAL_DEFAULTS = { min_score: 80, penalties: { low: 2, medium: 10, high: 30, critical: 100 },
  require_addressed: true, human_threads: true, check_threads: true, require_verifier: true };
const SEVERITY_KEYS = ["low", "medium", "high", "critical"];
const SEVERITIES = { low: "Baixa", medium: "Média", high: "Alta", critical: "Crítica" };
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
    return `um de severidade ${SEVERITIES[severity].toLowerCase()} deixa ${score} (${score >= min ? "aprova" : "solicita alterações"})`;
  });
  return `Sem achados, o score é 100. Entre os achados, ${parts.join(" e ")}.`;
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
        `#${pr.number}`), ". A mudança vale depois do merge.",
        pr.workflow ? " O PR também atualiza o workflow, para ele receber a chave do novo provedor." : "",
        pr.warning ? ` Atenção: ${pr.warning}` : "");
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
  state.checking = new Set();
  state.keyNotes = {};
  $("secrets").replaceChildren(); // a key typed for one repository must not be offered to another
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

// --- Install wizard -------------------------------------------------------------------------

const wiz = { options: null, repos: [], repo: null, inspect: null, step: 0, preview: null };
const STEP_COUNT = 5;

function link(href, text) {
  return el("a", { href, target: "_blank", rel: "noopener noreferrer" }, text);
}

function secretLine(name, value, extra = "") {
  const known = wiz.inspect?.secrets?.[name];
  const text = known === true ? "já cadastrada no repositório" : known === false ? "ainda não cadastrada" : "não consegui conferir";
  return el("span", { class: `secret ${known === true ? "ok" : known === false ? "error" : ""}` }, text + extra);
}

async function loadWizard() {
  if (wiz.options) return;
  try {
    wiz.options = await api("/api/install/options");
  } catch (error) {
    status("w-status", error.message, "error");
    return;
  }
  const presets = Object.entries(wiz.options.presets); // the panel sends the default one first
  options($("w-preset"), [...presets.map(([k]) => k), "custom"], presets[0][0],
    { ...Object.fromEntries(presets.map(([k, v]) => [k, v.label])), custom: "Personalizado" });
  options($("w-verifier"), ["", ...presets.map(([k]) => k)], "",
    { "": "nenhum", ...Object.fromEntries(presets.map(([k, v]) => [k, v.label])) });
  options($("w-provider"), Object.keys(wiz.options.providers), presets[0][1].provider, PROVIDER_LABELS);
  options($("w-runner"), wiz.options.runners, "github", RUNNER_LABELS);
  $("w-posthog-host").value = wiz.options.posthog_ingest;
  applyPreset();
  loadRepos();
}

function applyPreset() {
  const preset = wiz.options.presets[$("w-preset").value];
  if (preset) {
    $("w-provider").value = preset.provider;
    $("w-model").value = preset.model;
  }
  renderKeys();
  wizardCatalog();
}

function wizardCatalog() {
  const provider = $("w-provider").value;
  attachCatalog($("w-model"), provider, document.querySelector(`#w-keys input[name="${wiz.options.providers[provider]}"]`)?.value.trim());
}

async function loadRepos() {
  status("w-repos-status", "Carregando repositórios…");
  try {
    const data = await api("/api/install/repos");
    wiz.repos = data.repos;
    renderRepos();
    status("w-repos-status", wiz.repos.length ? `${wiz.repos.length} repositórios em que o token do painel pode escrever.`
      : "Nenhum repositório com escrita para o token do painel.", wiz.repos.length ? "" : "error");
  } catch (error) {
    status("w-repos-status", error.message, "error");
  }
}

function renderRepos() {
  const filter = $("w-filter").value.trim().toLowerCase();
  const shown = wiz.repos.filter((r) => r.repo.toLowerCase().includes(filter)).slice(0, 120);
  $("w-repos").replaceChildren(...shown.map((r) => el("button", {
    type: "button", class: `repo ${r.repo === wiz.repo ? "selected" : ""}`, onclick: () => selectRepo(r.repo),
  }, el("b", {}, r.repo), el("small", { class: "meta" }, el("span", {}, r.private ? "privado" : "público"),
    el("span", {}, r.default_branch || "?"), r.admin ? null : el("span", {}, "sem admin: secrets manuais")))));
}

async function selectRepo(repo) {
  wiz.repo = repo;
  wiz.inspect = null;
  wiz.preview = null;
  renderRepos();
  $("w-inspect").replaceChildren(el("p", { class: "status" }, `Conferindo ${repo}…`));
  try {
    wiz.inspect = await api("/api/install/inspect?" + new URLSearchParams({ repo }));
  } catch (error) {
    $("w-inspect").replaceChildren(el("p", { class: "status error" }, error.message));
    return;
  }
  const data = wiz.inspect;
  $("w-replace-workflow").checked = false;
  $("w-replace-config").checked = false;
  const items = [
    el("li", {}, `Branch base: ${data.branch}`),
    el("li", {}, data.workflow_exists ? "Já existe .github/workflows/codemurphy.yml: o PR só o substitui se você marcar no último passo."
      : "Sem workflow do CodeMurphy ainda."),
    el("li", {}, data.config_exists ? "Já existe .codemurphy.json: ele é mantido, a menos que você marque para substituir."
      : "Sem .codemurphy.json ainda: o PR cria."),
    data.release ? el("li", {}, `Versão do CodeMurphy: v${data.release.version} (${data.release.sha.slice(0, 7)})`)
      : el("li", { class: "secret error" }, data.release_error),
  ];
  $("w-inspect").replaceChildren(el("div", { class: "card" }, el("b", {}, repo), el("ul", {}, items)));
  renderKeys();
  renderApp();
}

function neededKeys() {
  const providers = wiz.options.providers;
  const names = [providers[$("w-provider").value]];
  const verifier = wiz.options.presets[$("w-verifier").value];
  if (verifier) names.push(providers[verifier.provider]);
  return [...new Set(names)];
}

function renderKeys() {
  if (!wiz.options) return;
  const typed = Object.fromEntries([...document.querySelectorAll("#w-keys input")].map((i) => [i.name, i.value]));
  $("w-keys").replaceChildren(...neededKeys().map((name) => el("label", {}, el("code", {}, name),
    el("input", { type: "password", name, value: typed[name] || "", autocomplete: "off", maxlength: 4000,
      placeholder: "cole a chave (opcional)",
      // With the key, the list keeps only the models it can use.
      onchange: () => { if (wiz.options.providers[$("w-provider").value] === name && CATALOGS.includes($("w-provider").value)) wizardCatalog(); } }),
    secretLine(name))));
}

function renderApp() {
  if (!wiz.options) return;
  const has = wiz.options.panel_has;
  const slug = wiz.options.app_slug;
  const secret = wiz.inspect?.secrets?.CODEMURPHY_APP_PRIVATE_KEY;
  const variable = wiz.inspect?.variables?.CODEMURPHY_APP_CLIENT_ID;
  const canCopy = has.app_private_key || has.app_client_id;
  $("w-copy-app").disabled = !canCopy;
  if (!canCopy) $("w-copy-app").checked = false;
  $("w-app").replaceChildren(el("div", { class: "card" }, el("ol", {},
    el("li", {}, link(`https://github.com/apps/${slug}/installations/new`, `Instale o App ${slug}`),
      " e marque este repositório (o GitHub não deixa o painel fazer isso por você)."),
    el("li", {}, "Segredo CODEMURPHY_APP_PRIVATE_KEY: ",
      secret === true ? "já cadastrado." : has.app_private_key ? "o painel grava a chave que ele guarda." : "cadastre à mão (o painel não tem a chave)."),
    el("li", {}, "Variável CODEMURPHY_APP_CLIENT_ID: ",
      variable === true ? "já cadastrada." : has.app_client_id ? "o painel grava o Client ID." : "cadastre à mão (defina install.app.client_id no painel)."),
  ), el("p", { class: "hint" }, "Sem o App, as revisões saem como github-actions[bot] e o veredito formal não é publicado.")));
  const posthog = wiz.inspect?.secrets?.POSTHOG_PROJECT_KEY;
  $("w-posthog-hint").textContent = posthog === true ? "POSTHOG_PROJECT_KEY já existe no repositório; deixe a chave em branco para mantê-la."
    : has.posthog_project_key ? "Em branco, o painel grava a project key que ele guarda." : "";
}

function publishChoice() {
  return document.querySelector("input[name=w-publish]:checked").value;
}

function renderPublish() {
  const choice = publishChoice();
  $("w-approval").closest("label").hidden = choice === "comment";
  $("w-score").closest("label").hidden = choice === "comment" || !$("w-approval").checked;
}

function collect() {
  const choice = publishChoice();
  const preset = $("w-preset").value;
  const primary = preset === "custom" ? { provider: $("w-provider").value, model: $("w-model").value.trim() }
    : { preset, provider: $("w-provider").value, model: $("w-model").value.trim() };
  const approval = choice !== "comment" && $("w-approval").checked ? { min_score: Number($("w-score").value) } : null;
  const secrets = {};
  for (const input of document.querySelectorAll("#w-keys input")) if (input.value.trim()) secrets[input.name] = input.value;
  const telemetry = { enabled: $("w-telemetry").checked, host: $("w-posthog-host").value.trim() };
  if (telemetry.enabled && $("w-posthog-key").value.trim()) secrets.POSTHOG_PROJECT_KEY = $("w-posthog-key").value;
  return {
    repo: wiz.repo, primary, verifier: $("w-verifier").value ? { preset: $("w-verifier").value } : null,
    runner: $("w-runner").value, publish: choice !== "observe",
    review_mode: choice === "comment" || (choice === "observe" && !approval) ? "comment" : "approve-reject",
    approval, min_severity: $("w-severity").value, language: $("w-language").value.trim() || null,
    telemetry, secrets, copy_app: $("w-copy-app").checked,
    replace_workflow: $("w-replace-workflow").checked, replace_config: $("w-replace-config").checked,
  };
}

function summaryCard(opts) {
  const mode = !opts.publish ? (opts.approval ? `observação, com o score (aprovaria com ${opts.approval.min_score}+)` : "observação")
    : opts.review_mode === "comment" ? "comentários na PR" : `aprova ou solicita alterações (score mínimo ${opts.approval?.min_score ?? "—"})`;
  const stored = Object.keys(opts.secrets);
  const items = [
    el("li", {}, `Repositório ${opts.repo}, branch ${wiz.inspect?.branch}`),
    el("li", {}, `Modelo: ${$("w-model").value} (${PROVIDER_LABELS[$("w-provider").value]})`
      + (opts.verifier ? `, verificador ${wiz.options.presets[opts.verifier.preset].label}` : "")),
    el("li", {}, `Modo: ${mode}; jobs em ${RUNNER_LABELS[opts.runner] || opts.runner}`),
    el("li", {}, `Métricas no PostHog: ${opts.telemetry.enabled ? "sim" : "não"}`),
    el("li", {}, stored.length ? `Secrets que vou gravar: ${stored.join(", ")}` : "Nenhuma chave digitada para gravar."),
  ];
  if (wiz.inspect?.config_exists && !opts.replace_config) {
    items.push(el("li", { class: "secret error" }, "O .codemurphy.json existente será mantido: modelo, publicação e score "
      + "acima não serão aplicados. Marque “Substituir o .codemurphy.json existente” para usá-los."));
  }
  const appReady = wiz.inspect?.secrets?.CODEMURPHY_APP_PRIVATE_KEY === true || (opts.copy_app && wiz.options.panel_has.app_private_key);
  if (opts.publish && opts.review_mode === "approve-reject" && !appReady) {
    items.push(el("li", { class: "secret error" }, "Aprovar/solicitar alterações exige o GitHub App: sem ele o job falha ao publicar."));
  }
  return el("div", { class: "card" }, el("b", {}, "Resumo"), el("ul", {}, items));
}

async function preview() {
  wiz.preview = null;
  $("w-result").replaceChildren();
  $("w-workflow").textContent = "";
  $("w-config").textContent = "";
  const opts = collect();
  $("w-summary").replaceChildren(summaryCard(opts));
  status("w-preview-status", "Gerando os arquivos…");
  try {
    // The preview never needs the secret values.
    wiz.preview = await api("/api/install/preview", { options: { ...opts, secrets: {} } });
    $("w-workflow").textContent = wiz.preview.workflow;
    $("w-config").textContent = wiz.preview.config;
    status("w-preview-status", `Action fixada em v${wiz.preview.release.version} (${wiz.preview.release.sha.slice(0, 7)}).`, "ok");
  } catch (error) {
    status("w-preview-status", error.message, "error");
  }
  $("w-install").disabled = !wiz.preview;
}

async function runInstall() {
  $("w-install").disabled = true;
  status("w-status", "Abrindo o PR e gravando os secrets…");
  try {
    const result = await api("/api/install", { options: collect() });
    for (const input of document.querySelectorAll("#w-keys input, #w-posthog-key")) input.value = "";
    const steps = result.steps.map((s) => el("li", { class: `secret ${s.ok ? "ok" : "error"}` },
      s.kind === "secret" ? `Segredo ${s.name}: ${s.ok ? "gravado" : "não gravado (" + (s.error || "erro") + ")"}`
        : `Variável ${s.name}: ${s.ok ? "gravada" : "não gravada (" + (s.error || "erro") + ")"}`));
    const missing = neededKeys().filter((n) => wiz.inspect?.secrets?.[n] !== true && !result.steps.some((s) => s.name === n && s.ok));
    const next = [
      ...missing.map((n) => el("li", {}, `Cadastre o segredo ${n} em `,
        link(`https://github.com/${wiz.repo}/settings/secrets/actions`, "Settings → Secrets"), ".")),
      el("li", {}, link(result.app_install_url, "Confira se o GitHub App está instalado"), " neste repositório."),
      el("li", {}, "Revise e faça o merge do PR. O CodeMurphy passa a rodar nas próximas PRs."),
    ];
    $("w-result").replaceChildren(el("div", { class: "card" },
      el("b", {}, "PR aberto: "), link(result.url, `${wiz.repo}#${result.number}`),
      result.kept_config ? el("p", { class: "hint" }, "O .codemurphy.json existente foi mantido.") : null,
      steps.length ? el("ul", {}, steps) : null,
      el("p", {}, el("b", {}, "Próximos passos")), el("ul", {}, next)));
    if (![...$("c-repo").options].some((o) => o.value === wiz.repo)) {
      $("c-repo").append(el("option", { value: wiz.repo }, wiz.repo));
      $("m-repo").append(el("option", { value: wiz.repo }, wiz.repo));
      $("e-repo").append(el("option", { value: wiz.repo }, wiz.repo));
    }
    status("w-status", "Pronto.", "ok");
  } catch (error) {
    status("w-status", error.message, "error");
    $("w-install").disabled = false;
  }
}

function goStep(step) {
  if (step > 0 && !wiz.inspect) { status("w-status", "Escolha um repositório primeiro.", "error"); return; }
  if (step > 0 && !wiz.inspect.release) { status("w-status", wiz.inspect.release_error, "error"); return; }
  if (step > 1 && !$("w-model").value.trim()) { status("w-status", "Informe o modelo.", "error"); return; }
  status("w-status", "");
  wiz.step = step;
  for (const node of document.querySelectorAll(".wstep")) node.hidden = Number(node.dataset.step) !== step;
  for (const node of document.querySelectorAll("#w-steps li")) {
    const n = Number(node.dataset.step);
    node.classList.toggle("active", n === step);
    node.classList.toggle("done", n < step);
  }
  $("w-back").disabled = step === 0;
  $("w-next").hidden = step === STEP_COUNT - 1;
  $("w-install").hidden = step !== STEP_COUNT - 1;
  if (step === 4) preview();
}

function bindWizard() {
  $("w-filter").addEventListener("input", renderRepos);
  $("w-reload").addEventListener("click", loadRepos);
  $("w-preset").addEventListener("change", applyPreset);
  $("w-provider").addEventListener("change", () => {
    $("w-preset").value = "custom";
    if (CATALOGS.includes($("w-provider").value)) $("w-model").value = "";
    renderKeys();
    wizardCatalog();
  });
  $("w-model").addEventListener("input", () => {
    const preset = wiz.options.presets[$("w-preset").value];
    if (preset && preset.model !== $("w-model").value.trim()) $("w-preset").value = "custom";
  });
  $("w-verifier").addEventListener("change", renderKeys);
  for (const radio of document.querySelectorAll("input[name=w-publish]")) radio.addEventListener("change", renderPublish);
  $("w-approval").addEventListener("change", renderPublish);
  $("w-telemetry").addEventListener("change", (e) => { $("w-telemetry-fields").hidden = !e.target.checked; });
  for (const id of ["w-replace-workflow", "w-replace-config"]) {
    $(id).addEventListener("change", () => {
      $("w-summary").replaceChildren(summaryCard(collect()));
      $("w-install").disabled = !wiz.preview;
    });
  }
  $("w-back").addEventListener("click", () => goStep(Math.max(0, wiz.step - 1)));
  $("w-next").addEventListener("click", () => goStep(Math.min(STEP_COUNT - 1, wiz.step + 1)));
  for (const node of document.querySelectorAll("#w-steps li")) {
    node.addEventListener("click", () => { if (Number(node.dataset.step) < wiz.step) goStep(Number(node.dataset.step)); });
  }
  $("w-install").addEventListener("click", runInstall);
  renderPublish();
  goStep(0);
}

// --- Start ----------------------------------------------------------------------------------

const TABS = { overview: "Visão geral", runs: "Execuções", errors: "Erros", evaluate: "Avaliar respostas", models: "Modelos",
  install: "Instalar" };

function showTab(name) {
  if (!Object.hasOwn(TABS, name)) name = "overview";
  for (const button of document.querySelectorAll("nav button")) {
    const active = button.dataset.tab === name;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  }
  $("page-title").textContent = TABS[name];
  for (const tab of Object.keys(TABS)) $(`tab-${tab}`).hidden = tab !== name;
  $("filters").hidden = !["overview", "runs", "errors"].includes(name);
  if (location.hash.slice(1) !== name) history.replaceState(null, "", "#" + name);
  if (name === "models" && !state.config) loadConfig();
  if (name === "install") loadWizard();
  if (name === "evaluate") loadJudges();
}

function refresh() {
  loadActivity();
  loadMetrics();
}

async function start() {
  try {
    state.info = await api("/api/state");
  } catch (error) {
    status("a-status", error.message, "error");
    return;
  }
  $("version").textContent = "v" + state.info.version;
  for (const repo of state.info.repos) {
    for (const id of ["m-repo", "c-repo", "e-repo"]) $(id).append(el("option", { value: repo }, repo));
  }
  if (state.info.dashboard_url) {
    $("dashboard-link").href = state.info.dashboard_url;
    $("dashboard-link").hidden = false;
  }
  for (const button of document.querySelectorAll("nav button")) button.addEventListener("click", () => showTab(button.dataset.tab));
  window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
  $("m-refresh").addEventListener("click", refresh);
  $("m-days").addEventListener("change", refresh);
  $("m-repo").addEventListener("change", refresh);
  $("c-repo").addEventListener("change", () => loadConfig());
  $("c-reload").addEventListener("click", () => loadConfig());
  bindReviewFields();
  bindWizard();
  bindActivity();
  if (!state.info.github) status("c-status", "O painel não tem token do GitHub: a edição de modelos fica indisponível.", "error");
  showTab(location.hash.slice(1));
  refresh();
}

document.addEventListener("DOMContentLoaded", start);
