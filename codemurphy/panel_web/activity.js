"use strict";
// Run history, grouped errors and ad hoc evaluations. Uses the helpers of app.js; server values are written as text.

const activity = { runs: [], sources: [], errors: null, filter: "all", request: 0, judges: null, source: "pr", run: null };
const RUN_STATES = { ok: ["Concluída", "✓"], failed: ["Falhou", "✕"], running: ["Em andamento", "●"],
  skipped: ["Pulada", "–"], cancelled: ["Cancelada", "–"] };
const PUBLICATION = { APPROVE: "Aprovado", REQUEST_CHANGES: "Alterações solicitadas", posted: "Publicada",
  "already-posted": "Já publicada", withheld: "Suspensa", skipped: "Ignorada", failed: "Falhou", none: "Sem publicação" };
const VERDICTS = { correct: ["Correto", "ok"], partial: ["Parcial", "warn"], wrong: ["Errado", "failed"],
  unverifiable: ["Não verificável", "skipped"] };

// --- Browser storage and clipboard ----------------------------------------------------------

function stored(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem("codemurphy." + key)) ?? fallback;
  } catch {
    return fallback;
  }
}

function store(key, value) {
  try {
    localStorage.setItem("codemurphy." + key, JSON.stringify(value));
  } catch { /* A full or blocked storage only loses the preference. */ }
}

async function copy(text) {
  // navigator.clipboard needs HTTPS; the panel is often opened as http://host:port inside the tailnet.
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* try the older way */ }
  }
  const area = el("textarea", { class: "offscreen", readonly: true });
  area.value = text;
  // Inside an open dialog the rest of the page cannot be focused.
  (document.querySelector("dialog[open]") || document.body).append(area);
  area.select();
  const done = document.execCommand("copy");
  area.remove();
  return done;
}

function when(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function duration(seconds) {
  if (seconds == null) return "—";
  return seconds < 60 ? `${number(seconds)} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;
}

function badge(text, kind, icon = "") {
  return el("span", { class: `badge ${kind}` }, icon ? el("i", { "aria-hidden": "true" }, icon) : null, text);
}

function runBadge(value) {
  const [label, icon] = RUN_STATES[value] || RUN_STATES.failed;
  return badge(label, value, icon);
}

// --- Coding assistants ----------------------------------------------------------------------

function myTools() {
  const chosen = stored("tools", null);
  const tools = Array.isArray(chosen) ? ASSISTANTS.filter((t) => chosen.includes(t.id)) : ASSISTANTS;
  return tools.length ? tools : ASSISTANTS;
}

// Buttons that hand over the prompt as it is when clicked, so edits made in the box count.
function toolButtons(readPrompt, repo) {
  const note = el("p", { class: "hint", role: "status" });
  const buttons = myTools().map((tool, index) => el("button", { type: "button", class: index === 0 ? "primary" : "",
    title: tool.command ? `Copia o comando para abrir o ${tool.name} no terminal` : `Abre o ${tool.name} com o prompt preenchido`,
    onclick: async () => {
      const prompt = readPrompt();
      if (!prompt) return;
      const target = openWith(tool, prompt, repo(), stored("folder", ""));
      if (target.command) {
        note.textContent = await copy(target.command) ? `Comando do ${tool.name} copiado. Cole no terminal`
          + (stored("folder", "") ? "." : ", dentro da pasta do repositório.") : "Não consegui copiar. Use “Copiar prompt”.";
        return;
      }
      window.location.href = target.href;
      note.textContent = `Abrindo o ${tool.name}. Se nada acontecer, ele não está instalado ou nunca foi aberto neste computador: `
        + "use “Copiar prompt”." + (target.cut ? " O prompt foi encurtado para caber no link." : "");
    } }, tool.command ? `Copiar comando: ${tool.name}` : `Abrir no ${tool.name}`));
  const copyButton = el("button", { type: "button", onclick: async () => {
    const prompt = readPrompt();
    if (prompt) note.textContent = await copy(prompt) ? "Prompt copiado." : "Não consegui copiar: selecione o texto e copie à mão.";
  } }, "Copiar prompt");
  return el("div", {}, el("div", { class: "tools" }, buttons, copyButton), note);
}

function openTools() {
  const current = new Set(myTools().map((t) => t.id));
  $("tools-list").replaceChildren(...ASSISTANTS.map((tool) => el("label", { class: "check" },
    el("input", { type: "checkbox", value: tool.id, checked: current.has(tool.id) }), tool.name,
    el("small", {}, tool.command ? "copia um comando de terminal" : "abre direto"))));
  $("tools-folder").value = stored("folder", "");
  $("tools-dialog").showModal();
}

function saveTools() {
  store("tools", [...document.querySelectorAll("#tools-list input:checked")].map((i) => i.value));
  store("folder", $("tools-folder").value.trim());
  $("tools-dialog").close();
  renderErrors();
  renderLocalEvaluation();
}

// --- Loading --------------------------------------------------------------------------------

async function loadActivity() {
  const request = ++activity.request;
  const params = period();
  status("a-status", "Carregando…");
  status("errors-status", "Lendo as execuções que falharam…");
  activity.errors = null;
  $("errors-list").replaceChildren();
  $("attention").replaceChildren(el("p", { class: "status" }, "Carregando…"));
  const errors = api("/api/errors?" + params).then((data) => ({ data }), (error) => ({ error }));
  try {
    const data = await api("/api/runs?" + params);
    if (request !== activity.request) return;
    activity.runs = data.runs;
    activity.sources = data.sources;
    renderHealth();
    renderChart();
    renderRuns(data.telemetry_error);
    renderPulls();
    status("a-status", `Atualizado às ${new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })}`);
  } catch (error) {
    if (request !== activity.request) return;
    status("a-status", error.message, "error");
  }
  const result = await errors;
  if (request !== activity.request) return;
  if (result.error) {
    status("errors-status", result.error.message, "error");
    $("attention").replaceChildren(el("p", { class: "status error" }, result.error.message));
    return;
  }
  activity.errors = result.data;
  renderErrors();
}

// --- Overview -------------------------------------------------------------------------------

function median(values) {
  const sorted = values.filter((v) => v != null).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function renderHealth() {
  const count = (name) => activity.runs.filter((r) => r.state === name).length;
  const ok = count("ok"), failed = count("failed"), done = ok + failed;
  if (!activity.runs.length) {
    $("health").replaceChildren(empty("Nenhuma execução do CodeMurphy no período."));
    return;
  }
  $("health").replaceChildren(kpis([
    ["Execuções", number(activity.runs.length)],
    ["Taxa de sucesso", done ? number(Math.round((100 * ok) / done), "%") : "—"],
    ["Falhas", number(failed), failed ? "bad" : ""],
    ["Puladas ou canceladas", number(count("skipped") + count("cancelled"))],
    ["Duração mediana", duration(median(activity.runs.filter((r) => r.state === "ok").map((r) => r.seconds)))],
  ]));
}

function svg(tag, attrs, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

function dayKey(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function renderChart() {
  const box = $("daily-chart");
  if (!activity.runs.length) { box.replaceChildren(empty("Sem execuções no período.")); return; }
  const series = [["ok", "Concluídas"], ["failed", "Falhas"], ["other", "Puladas, canceladas ou em andamento"]];
  const days = new Map();
  for (let i = Number($("m-days").value); i >= 0; i--) {
    const date = new Date();
    date.setDate(date.getDate() - i);
    days.set(dayKey(date), { ok: 0, failed: 0, other: 0 });
  }
  for (const run of activity.runs) {
    const day = run.at && days.get(dayKey(new Date(run.at)));
    if (day) day[run.state === "ok" || run.state === "failed" ? run.state : "other"] += 1;
  }
  const rows = [...days];
  const max = Math.max(1, ...rows.map(([, d]) => d.ok + d.failed + d.other));
  const width = 1000, height = 190, left = 34, bottom = 22, top = 10;
  const step = (width - left) / rows.length, bar = Math.min(24, step * 0.7);
  const scale = (height - bottom - top) / max;
  const tip = el("div", { class: "tip", hidden: true });
  const plot = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "Execuções por dia, por resultado" });
  for (const value of new Set([0, Math.ceil(max / 2), max])) {
    const y = height - bottom - value * scale;
    plot.append(svg("line", { class: "gridline", x1: left, x2: width, y1: y, y2: y }),
      svg("text", { x: left - 8, y: y + 4, "text-anchor": "end" }, String(value)));
  }
  rows.forEach(([day, counts], i) => {
    const x = left + i * step + (step - bar) / 2;
    let y = height - bottom;
    for (const [name] of series) {
      if (!counts[name]) continue;
      const h = counts[name] * scale;
      y -= h;
      plot.append(svg("rect", { class: `bar ${name}`, x, y: y + 1, width: bar, height: Math.max(1, h - 2), rx: 2 }));
    }
    const label = `${day.slice(8)}/${day.slice(5, 7)}`;
    if (i % Math.ceil(rows.length / 12) === 0) {
      plot.append(svg("text", { x: left + i * step + step / 2, y: height - 5, "text-anchor": "middle" }, label));
    }
    const hit = svg("rect", { class: "hit", x: left + i * step, y: 0, width: step, height: height - bottom });
    hit.addEventListener("pointerenter", () => {
      tip.replaceChildren(el("b", {}, label), ...series.map(([name, text]) => el("div", {}, el("i", { class: `dot ${name}` }),
        `${text}: ${counts[name]}`)));
      tip.hidden = false;
      const area = box.getBoundingClientRect(), mark = hit.getBoundingClientRect();
      tip.style.left = `${Math.min(area.width - tip.offsetWidth - 8, Math.max(8, mark.left - area.left + mark.width / 2 - tip.offsetWidth / 2))}px`;
    });
    hit.addEventListener("pointerleave", () => { tip.hidden = true; });
    plot.append(hit);
  });
  box.replaceChildren(el("div", { class: "legend" }, series.map(([name, text]) => el("span", {}, el("i", { class: `dot ${name}` }), text))),
    plot, tip);
}

// --- Runs -----------------------------------------------------------------------------------

function sourceNotes(telemetryError) {
  const notes = [];
  const missing = activity.sources.filter((s) => s.missing).map((s) => s.repo);
  if (missing.length) notes.push(`Sem o workflow codemurphy.yml (ou sem acesso do token): ${missing.join(", ")}.`);
  for (const s of activity.sources) {
    if (s.error) notes.push(`${s.repo}: ${s.error}`);
    if (s.total > 100) notes.push(`${s.repo}: mostrando as 100 execuções mais recentes de ${s.total}.`);
  }
  if (telemetryError) notes.push(`Sem custo e achados: ${telemetryError}.`);
  return notes.map((note) => el("p", { class: "hint" }, note));
}

function renderRuns(telemetryError) {
  if (telemetryError !== undefined) $("run-notes").replaceChildren(...sourceNotes(telemetryError));
  const groups = { all: () => true, failed: (r) => r.state === "failed", ok: (r) => r.state === "ok",
    other: (r) => !["ok", "failed"].includes(r.state) };
  const labels = { all: "Todas", failed: "Falhas", ok: "Concluídas", other: "Outras" };
  $("run-states").replaceChildren(...Object.entries(groups).map(([name, test]) => el("button", { type: "button",
    class: activity.filter === name ? "active" : "", "aria-pressed": String(activity.filter === name),
    onclick: () => { activity.filter = name; renderRuns(); } }, `${labels[name]} (${activity.runs.filter(test).length})`)));
  const words = $("run-search").value.trim().toLowerCase();
  const shown = activity.runs.filter(groups[activity.filter]).filter((r) => !words
    || `#${r.pr} ${r.title} ${r.branch} ${r.repo} ${r.review?.model}`.toLowerCase().includes(words));
  if (!shown.length) { $("runs-table").replaceChildren(empty("Nenhuma execução com esse filtro.")); return; }
  $("runs-table").replaceChildren(el("div", { class: "scroll" }, el("table", { class: "runs" },
    el("thead", {}, el("tr", {}, ["Resultado", "Pull request", "Repositório", "Quando", "Duração", "Achados", "Custo", ""]
      .map((h) => el("th", { class: ["Duração", "Achados", "Custo"].includes(h) ? "num" : "" }, h)))),
    el("tbody", {}, shown.map((r) => el("tr", {},
      el("td", {}, runBadge(r.state)),
      el("td", { class: "wide" }, el("b", {}, r.pr ? `#${r.pr} ` : ""), r.title || r.branch || "—"),
      el("td", {}, r.repo),
      el("td", {}, when(r.at)),
      el("td", { class: "num" }, duration(r.seconds)),
      el("td", { class: "num" }, number(r.review?.findings)),
      el("td", { class: "num" }, r.review?.usd == null ? "—" : usd.format(r.review.usd)),
      el("td", {}, r.id ? el("button", { type: "button", "aria-label": `Detalhes da execução ${r.id}`, onclick: () => openRun(r) }, "Detalhes") : null)))))));
}

function findingCard(item, ...extra) {
  return el("div", { class: "finding" },
    el("div", { class: "row" }, el("b", {}, item.title), item.severity ? badge(item.severity, "plain") : null),
    item.path ? el("code", {}, item.path + (item.line ? `:${item.line}` : "")) : null, ...extra);
}

async function openRun(run) {
  const box = $("run-detail");
  const close = el("button", { type: "button", onclick: () => $("run-dialog").close() }, "Fechar");
  const head = [el("div", { class: "title" }, el("h2", { id: "run-title" }, run.pr ? `#${run.pr} ${run.title || ""}` : run.title || "Execução"), close),
    el("p", { class: "row" }, runBadge(run.state), run.repo, " · ", when(run.at), " · ", duration(run.seconds))];
  const actions = el("div", { class: "tools" }, run.url ? link(run.url, "Abrir no GitHub ↗") : null,
    run.state === "running" ? null : el("button", { type: "button", onclick: () => { $("run-dialog").close(); evaluateRun(run); } }, "Avaliar respostas"));
  box.replaceChildren(...head, actions, el("p", { class: "status" }, "Carregando…"));
  if (!$("run-dialog").open) $("run-dialog").showModal();
  activity.open = run.id;
  let data;
  try {
    data = await api("/api/run?" + new URLSearchParams({ repo: run.repo, id: run.id }));
  } catch (error) {
    if (activity.open === run.id) box.replaceChildren(...head, actions, el("p", { class: "status error" }, error.message));
    return;
  }
  if (activity.open !== run.id) return;
  const parts = [];
  if (data.issues.length) {
    parts.push(el("h3", {}, "O que deu errado"), ...data.issues.map((i) => el("div", { class: "finding" },
      i.job ? el("small", {}, [i.job, i.step].filter(Boolean).join(" / ")) : null, el("p", { class: "message" }, i.message))),
    el("button", { type: "button", onclick: () => { $("run-dialog").close(); showTab("errors"); } }, "Ver prompt de correção em Erros"));
  }
  const review = run.review;
  if (review) {
    parts.push(el("h3", {}, "Revisão"), el("ul", {}, [
      ["Modelo", review.model], ["Tempo da revisão", review.seconds == null ? null : duration(review.seconds)],
      ["Publicação", PUBLICATION[review.publication] || review.publication],
      ["Custo estimado", review.usd == null ? null : usd.format(review.usd)]]
      .filter(([, value]) => value).map(([label, value]) => el("li", {}, `${label}: ${value}`))));
  }
  const report = data.report;
  parts.push(el("h3", {}, "Achados"));
  if (!report) parts.push(empty("Esta execução não guardou o relatório, ou ele já expirou (7 dias por padrão)."));
  else if (report.skipped) parts.push(empty(`Revisão pulada: ${report.skipped}`));
  else if (!report.findings.length) parts.push(empty("Nenhum achado nesta execução."));
  else parts.push(...report.findings.map((f) => findingCard(f, el("p", {}, f.text))));
  if (data.jobs.length) {
    parts.push(el("h3", {}, "Jobs"), el("ul", {}, data.jobs.map((j) => el("li", {}, link(j.url, j.name), ` · ${j.conclusion} · ${duration(j.seconds)}`))));
  }
  box.replaceChildren(...head, actions, ...parts);
}

// --- Errors ---------------------------------------------------------------------------------

function errorCard(error) {
  const prompt = el("textarea", { rows: 14, spellcheck: false, "aria-label": "Prompt de correção" });
  prompt.value = error.prompt;
  return el("article", { class: `card error-card ${error.active ? "active" : ""}` },
    el("div", { class: "row" }, el("h3", {}, error.title), error.active ? badge("Falhou na última execução", "failed", "✕") : badge("Não voltou na última execução", "skipped", "–")),
    el("p", { class: "hint" }, `${error.repo} · ${error.count} ${error.count === 1 ? "vez" : "vezes"} · última em ${when(error.last)}`),
    el("p", { class: "message" }, error.message),
    el("p", {}, error.cause),
    toolButtons(() => prompt.value.trim(), () => error.repo),
    el("details", {}, el("summary", {}, "Ver ou editar o prompt"), prompt),
    el("details", {}, el("summary", {}, "Execuções afetadas"), el("ul", {}, error.runs.map((r) => el("li", {}, when(r.at), " ",
      r.url ? link(r.url, r.pr ? `PR #${r.pr}` : `execução ${r.id}`) : r.pr ? `PR #${r.pr}` : "")))));
}

function renderErrors() {
  const data = activity.errors;
  if (!data) return;
  const active = data.errors.filter((e) => e.active);
  $("errors-badge").textContent = active.length;
  $("errors-badge").hidden = !active.length;
  const skipped = data.finished > data.inspected ? ` Li ${data.inspected} das ${data.finished} execuções concluídas no período.` : "";
  status("errors-status", (data.telemetry_error ? `Sem a telemetria: ${data.telemetry_error}.` : "") + skipped);
  $("errors-list").replaceChildren(...(data.errors.length ? data.errors.map(errorCard) : [empty(data.finished
    ? "Nenhum erro nas execuções do período." : "Nenhuma execução concluída no período.")]));
  $("attention").replaceChildren(...(active.length ? active.slice(0, 3).map((e) => el("div", { class: "card row" },
    badge("Falhou na última execução", "failed", "✕"), el("span", { class: "grow" }, el("b", {}, e.title), ` · ${e.repo} · ${e.count} ${e.count === 1 ? "vez" : "vezes"}`),
    el("button", { type: "button", onclick: () => showTab("errors") }, "Corrigir")))
    : [empty(data.finished ? "Nenhum erro ativo: a última execução de cada repositório passou."
      : "Nenhuma execução concluída no período para avaliar.")]));
}

// --- Evaluation -----------------------------------------------------------------------------

async function loadJudges() {
  if (activity.judges) return;
  try {
    activity.judges = await api("/api/evaluate/options");
  } catch (error) {
    status("e-status", error.message, "error");
    return;
  }
  const { judges, keys, providers } = activity.judges;
  const ready = (provider) => keys.includes(providers[provider]);
  const names = Object.keys(judges);
  options($("e-judge"), [...names, "custom"], names.find((n) => ready(judges[n].provider)) || names[0],
    { ...Object.fromEntries(names.map((n) => [n, judges[n].label + (ready(judges[n].provider) ? "" : " (pede chave)")])),
      custom: "Outro modelo…" });
  options($("e-provider"), Object.keys(providers), "openrouter", PROVIDER_LABELS);
  renderJudge();
  renderLocalEvaluation();
  renderEvaluations();
}

function renderJudge() {
  const custom = $("e-judge").value === "custom";
  for (const node of document.querySelectorAll("#tab-evaluate .custom")) node.hidden = !custom;
  const provider = custom ? $("e-provider").value : activity.judges.judges[$("e-judge").value].provider;
  const env = activity.judges.providers[provider];
  $("e-key-field").hidden = activity.judges.keys.includes(env);
  $("e-key-label").textContent = `Chave ${env}`;
  $("e-key").value = "";
  if (custom) attachCatalog($("e-model"), provider);
}

function renderPulls() {
  const seen = new Map();
  for (const run of activity.runs) if (run.repo === $("e-repo").value && run.pr && !seen.has(run.pr)) seen.set(run.pr, run.title);
  $("e-prs").replaceChildren(...[...seen].map(([pr, title]) => el("option", { value: pr }, title || "")));
}

function setSource(name) {
  activity.source = name;
  for (const button of document.querySelectorAll("[data-source]")) button.classList.toggle("active", button.dataset.source === name);
  $("e-pr-fields").hidden = name !== "pr";
  $("e-text-fields").hidden = name !== "text";
  $("e-local").hidden = name !== "pr";
  setRun(name === "pr" ? activity.run : null);
}

function setRun(run) {
  activity.run = run;
  $("e-run").hidden = !run;
  if (run) $("e-run").textContent = `Usando o relatório da execução de ${when(run.at)}, se ainda existir; senão, os comentários do PR.`;
}

function evaluateRun(run) {
  showTab("evaluate");
  $("e-repo").value = run.repo;
  $("e-pr").value = run.pr || "";
  activity.run = run;
  setSource("pr");
  renderPulls();
}

function renderLocalEvaluation() {
  $("e-tools").replaceChildren(el("p", { class: "hint" }, "Abre a ferramenta com um prompt que lê o PR pelo gh e avalia os comentários publicados."),
    toolButtons(() => {
      const pr = Number($("e-pr").value);
      if (!(pr > 0)) { status("e-status", "Informe o número do PR.", "error"); return ""; }
      return evaluationPrompt($("e-repo").value, pr, $("e-focus").value.trim());
    }, () => $("e-repo").value));
}

function evaluationCard(result) {
  const counts = Object.entries(VERDICTS).map(([key, [label, kind]]) =>
    [result.items.filter((i) => i.verdict === key).length, label, kind]).filter(([n]) => n);
  const fit = { too_high: "severidade alta demais", too_low: "severidade baixa demais" };
  const origin = { report: "relatório da execução", comments: "comentários do PR", text: "texto colado" }[result.origin];
  return el("article", { class: "card" },
    el("div", { class: "score-row" },
      el("div", { class: "score" }, el("b", {}, result.score ?? "—"), el("span", {}, result.score == null ? "sem nota" : "de 100")),
      el("div", { class: "grow" }, el("h3", {}, result.repo ? `${result.repo}${result.pr ? ` #${result.pr}` : ""}` : "Texto colado"),
        el("p", { class: "row" }, counts.map(([n, label, kind]) => badge(`${n} ${label.toLowerCase()}`, kind)),
          result.missed.length ? badge(`${result.missed.length} ${result.missed.length > 1 ? "possíveis omissões" : "possível omissão"}`, "warn") : null),
        el("p", { class: "hint" }, `${result.judge} · ${origin} · ${number(result.seconds)} s`
          + (result.input_tokens == null ? "" : ` · ${number(result.input_tokens)} + ${number(result.output_tokens)} tokens`)))),
    el("p", {}, result.summary),
    result.total > result.items.length ? el("p", { class: "hint" }, `Avaliei ${result.items.length} de ${result.total} achados.`) : null,
    result.omitted_files ? el("p", { class: "hint" }, `${result.omitted_files} arquivo(s) ficaram fora do diff enviado (tamanho, binário ou caminho sensível).`) : null,
    result.items.length ? null : empty("A revisão não tinha achados; a IA conferiu só o que faltou."),
    result.items.map((item) => {
      const [label, kind] = VERDICTS[item.verdict] || ["Sem avaliação", "skipped"];
      return findingCard(item, el("p", { class: "row" }, badge(label, kind),
        item.usefulness == null ? null : `utilidade ${item.usefulness}/5`, fit[item.severity_fit] ? ` · ${fit[item.severity_fit]}` : null),
      el("p", {}, item.reason));
    }),
    result.missed.length ? [el("h3", {}, "Pode ter faltado"), result.missed.map((m) => findingCard(m, el("p", {}, m.reason)))] : null);
}

function renderEvaluations() {
  const past = stored("evaluations", []);
  $("e-history").replaceChildren(...(past.length ? [...past.map((entry) => el("details", { class: "past" },
    el("summary", {}, `${when(entry.at)} · ${entry.result.repo ? `${entry.result.repo} #${entry.result.pr ?? "?"}` : "Texto colado"} · nota ${entry.result.score ?? "—"} · ${entry.result.judge}`),
    evaluationCard(entry.result))), el("button", { type: "button", onclick: () => { store("evaluations", []); renderEvaluations(); } }, "Limpar")]
    : [empty("Nenhuma avaliação ainda.")]));
}

async function runEvaluation() {
  const target = activity.source === "text" ? { text: $("e-text").value, diff: $("e-diff").value }
    : { repo: $("e-repo").value, pr: Number($("e-pr").value) || null, run: activity.run?.id ?? null };
  const judge = $("e-judge").value === "custom" ? { provider: $("e-provider").value, model: $("e-model").value.trim() }
    : { preset: $("e-judge").value };
  if (!$("e-key-field").hidden) {
    if (!$("e-key").value.trim()) { status("e-status", "Cole a chave do provedor ou escolha outra IA.", "error"); return; }
    judge.key = $("e-key").value.trim();
  }
  $("e-run-button").disabled = true;
  $("e-result").replaceChildren();
  status("e-status", "Avaliando. Pode levar alguns minutos.");
  try {
    const result = await api("/api/evaluate", { target, judge, focus: $("e-focus").value.trim() || null });
    $("e-result").replaceChildren(evaluationCard(result));
    store("evaluations", [{ at: new Date().toISOString(), result }, ...stored("evaluations", [])].slice(0, 20));
    renderEvaluations();
    status("e-status", "Pronto.", "ok");
  } catch (error) {
    status("e-status", error.message, "error");
  } finally {
    $("e-run-button").disabled = false;
  }
}

function bindActivity() {
  $("run-search").addEventListener("input", () => renderRuns());
  for (const button of document.querySelectorAll("[data-tools]")) button.addEventListener("click", openTools);
  $("tools-save").addEventListener("click", saveTools);
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  }
  for (const button of document.querySelectorAll("[data-source]")) button.addEventListener("click", () => setSource(button.dataset.source));
  $("e-repo").addEventListener("change", () => { setRun(null); renderPulls(); });
  $("e-pr").addEventListener("input", () => setRun(null));
  $("e-judge").addEventListener("change", renderJudge);
  $("e-provider").addEventListener("change", renderJudge);
  $("e-run-button").addEventListener("click", runEvaluation);
}
