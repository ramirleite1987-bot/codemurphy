"use strict";
// Run history, grouped errors and ad hoc evaluations. Uses the helpers of app.js; server values are written as text.

const PAGE = 30;
const activity = { runs: [], sources: [], errors: null, filter: "all", limit: PAGE, error: null, prompts: new Map(), request: 0,
  judges: null, source: "pr", run: null };
const RUN_STATES = { ok: "Concluída", failed: "Falhou", running: "Em andamento", skipped: "Pulada", cancelled: "Cancelada" };
const PUBLICATION = { APPROVE: "Aprovado", REQUEST_CHANGES: "Alterações solicitadas", posted: "Publicada",
  "already-posted": "Já publicada", withheld: "Não publicada", skipped: "Ignorada", failed: "Falhou", none: "Sem publicação" };
const JOB_STATES = { success: "Concluído", failure: "Falhou", skipped: "Pulado", cancelled: "Cancelado", timed_out: "Tempo esgotado" };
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
  if (seconds < 59.5) return `${number(seconds)} s`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)} min` + (whole % 60 ? ` ${whole % 60} s` : "");
}

function times(count) {
  return `${count} ${count === 1 ? "vez" : "vezes"}`;
}

// Lucide icons (ISC licence). Only for state and for controls without text.
const ICONS = { alert: ["M12 8v4", "M12 16h.01", "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0"], chevron: ["m9 18 6-6-6-6"],
  refresh: ["M3 12a9 9 0 0 1 9-9 9.750 9.750 0 0 1 6.740 2.740L21 8", "M21 3v5h-5", "M21 12a9 9 0 0 1-9 9 9.750 9.750 0 0 1-6.740-2.740L3 16", "M8 16H3v5"] };

function icon(name) {
  return svg("svg", { class: "icon", viewBox: "0 0 24 24", "aria-hidden": "true" }, ...ICONS[name].map((d) => svg("path", { d })));
}

function badge(text, kind) {
  return el("span", { class: `state ${kind}` }, kind === "failed" ? icon("alert") : null, text);
}

// What the run ended in: the review's verdict when there is one, the state of the run otherwise.
function outcome(run) {
  const publication = run.review?.publication;
  if (run.state !== "ok" || !publication || ["none", "skipped"].includes(publication)) return RUN_STATES[run.state] || RUN_STATES.failed;
  return publication === "failed" ? "Publicação falhou" : PUBLICATION[publication] || RUN_STATES.ok;
}

function runBadge(run) {
  return badge(outcome(run), run.state === "ok" && run.review?.publication === "failed" ? "failed" : run.state);
}

function severity(value) {
  return value ? el("span", { class: "severity" }, SEVERITIES[value] || value) : null;
}

// --- Coding assistants ----------------------------------------------------------------------

function myTools() {
  const chosen = stored("tools", null);
  const tools = Array.isArray(chosen) ? ASSISTANTS.filter((t) => chosen.includes(t.id)) : ASSISTANTS;
  return tools.length ? tools : ASSISTANTS;
}

// Buttons that hand over the prompt as it is when clicked, so edits made in the box count.
// The first tool is the button; the others share a menu. `main` makes the button the page's filled one.
function toolButtons(readPrompt, repo, main = false) {
  const note = el("p", { class: "hint", role: "status" });
  const run = async (tool) => {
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
  };
  const button = (tool, close) => el("button", { type: "button", class: main && !close ? "primary" : "",
    title: tool.command ? `Copia o comando para abrir o ${tool.name} no terminal` : `Abre o ${tool.name} com o prompt preenchido`,
    onclick: () => { if (close) close(); run(tool); } }, tool.command ? `Copiar comando: ${tool.name}` : `Abrir no ${tool.name}`);
  const [first, ...others] = myTools();
  const menu = el("details", { class: "menu" });
  const close = () => { menu.open = false; };
  menu.append(el("summary", {}, "Outra ferramenta"), el("div", {}, others.map((tool) => button(tool, close)),
    el("button", { type: "button", onclick: () => { close(); openTools(); } }, "Escolher minhas ferramentas")));
  const copyButton = el("button", { type: "button", onclick: async () => {
    const prompt = readPrompt();
    if (prompt) note.textContent = await copy(prompt) ? "Prompt copiado." : "Não consegui copiar: selecione o texto e copie à mão.";
  } }, "Copiar prompt");
  return el("div", {}, el("div", { class: "tools" }, button(first), menu, copyButton), note);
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
  $("errors-split").hidden = true;
  $("attention").replaceChildren(notice("Procurando erros nas execuções…"));
  const errors = api("/api/errors?" + params).then((data) => ({ data }), (error) => ({ error }));
  try {
    const data = await api("/api/runs?" + params);
    if (request !== activity.request) return;
    activity.runs = data.runs;
    activity.sources = data.sources;
    renderHealth();
    renderChart();
    renderRecent();
    activity.limit = PAGE;
    renderRuns(data.telemetry_error);
    renderPulls();
    status("a-status", "");
    $("m-refresh").title = `Atualizar. Última leitura às ${new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })}`;
  } catch (error) {
    if (request !== activity.request) return;
    status("a-status", error.message, "error");
  }
  const result = await errors;
  if (request !== activity.request) return;
  if (result.error) {
    status("errors-status", result.error.message, "error");
    $("attention").replaceChildren(notice(result.error.message, "error"));
    return;
  }
  activity.errors = result.data;
  activity.prompts.clear();
  renderErrors();
}

// --- Overview -------------------------------------------------------------------------------

function median(values) {
  const sorted = values.filter((v) => v != null).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

// Every state of the box has the same height: the errors take seconds to arrive and must not push the page down.
function notice(text, kind = "") {
  return el("p", { class: `alert plain ${kind}` }, text);
}

function renderHealth() {
  const count = (name) => activity.runs.filter((r) => r.state === name).length;
  const ok = count("ok"), failed = count("failed"), running = count("running"), done = ok + failed;
  const none = !activity.runs.length;
  $("daily-chart").hidden = none;
  showFacts({ "duração mediana": duration(median(activity.runs.filter((r) => r.state === "ok").map((r) => r.seconds))) });
  if (none) {
    $("health").replaceChildren(empty("Nenhuma execução do CodeMurphy no período."));
    return;
  }
  $("health").replaceChildren(el("p", { class: "figure" }, done ? number(Math.round((100 * ok) / done), "%") : "—"),
    el("p", { class: "hint" }, "das execuções com sucesso"),
    el("ul", { class: "legend" }, [["ok", ok, ok === 1 ? "concluída" : "concluídas"], ["failed", failed, failed === 1 ? "falha" : "falhas"],
      ["other", activity.runs.length - done, running ? "puladas, canceladas ou em andamento" : "puladas ou canceladas"]]
      .map(([name, value, label]) => el("li", {}, el("i", { class: `dot ${name}` }), el("b", {}, value), label))));
}

function renderRecent() {
  $("recent").replaceChildren(...(activity.runs.length ? [el("div", { class: "title" }, el("h2", {}, "Execuções recentes"),
    el("button", { type: "button", class: "text", onclick: () => showTab("runs") }, "Ver todas as execuções")),
  runTable(activity.runs.slice(0, 5))] : []));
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

// One entry per day, from the oldest to `today`, with the runs of each result.
function dailyCounts(runs, length, today = new Date()) {
  const days = new Map();
  for (let i = length; i >= 0; i--) {
    days.set(dayKey(new Date(today.getFullYear(), today.getMonth(), today.getDate() - i)), { ok: 0, other: 0, failed: 0 });
  }
  for (const run of runs) {
    const day = run.at && days.get(dayKey(new Date(run.at)));
    if (day) day[run.state === "ok" || run.state === "failed" ? run.state : "other"] += 1;
  }
  return [...days];
}

function renderChart() {
  const box = $("daily-chart");
  const width = Math.floor(box.clientWidth);
  if (!activity.runs.length || !width) return; // hidden: the observer draws it when it shows
  const series = [["ok", "Concluídas"], ["other", "Outras"], ["failed", "Falhas"]];
  const rows = dailyCounts(activity.runs, Number($("m-days").value));
  const max = Math.max(1, ...rows.map(([, d]) => d.ok + d.failed + d.other));
  const height = 208, left = 28, bottom = 24, top = 6;
  const step = (width - left) / rows.length, bar = Math.max(1, Math.min(20, step * 0.64));
  const scale = (height - bottom - top) / max;
  const every = Math.ceil(56 / step);
  const tip = el("div", { class: "tip", hidden: true });
  const plot = svg("svg", { viewBox: `0 0 ${width} ${height}`, width, height, role: "img", "aria-label": "Execuções por dia, por resultado" });
  for (const value of max < 5 ? Array(max + 1).keys() : [0, Math.ceil(max / 2), max]) {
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
      plot.append(svg("rect", { class: `bar ${name}`, x, y: y + 1, width: bar, height: Math.max(1, h - 1) }));
    }
    const label = `${day.slice(8)}/${day.slice(5, 7)}`;
    const last = i === rows.length - 1;
    if ((rows.length - 1 - i) % every === 0 && (last || x > left + 8)) {
      plot.append(svg("text", { x: last ? width : x + bar / 2, y: height - 4, "text-anchor": last ? "end" : "middle" }, label));
    }
    const hit = svg("rect", { class: "hit", x: left + i * step, y: 0, width: step, height: height - bottom });
    hit.addEventListener("pointerenter", () => {
      tip.replaceChildren(el("b", {}, label), ...series.map(([name, text]) => el("div", {}, el("i", { class: `dot ${name}` }),
        `${text}: ${counts[name]}`)));
      tip.hidden = false;
      const area = box.getBoundingClientRect(), mark = hit.getBoundingClientRect();
      tip.style.left = `${Math.min(area.width - tip.offsetWidth, Math.max(0, mark.left - area.left + mark.width / 2 - tip.offsetWidth / 2))}px`;
    });
    hit.addEventListener("pointerleave", () => { tip.hidden = true; });
    plot.append(hit);
  });
  box.replaceChildren(plot, tip);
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
    onclick: () => { activity.filter = name; activity.limit = PAGE; renderRuns(); } }, `${labels[name]} (${activity.runs.filter(test).length})`)));
  const words = $("run-search").value.trim().toLowerCase();
  const shown = activity.runs.filter(groups[activity.filter]).filter((r) => !words
    || `#${r.pr} ${r.title} ${r.branch} ${r.repo} ${r.review?.model}`.toLowerCase().includes(words));
  $("runs-more").hidden = shown.length <= activity.limit;
  $("runs-table").replaceChildren(shown.length ? runTable(shown.slice(0, activity.limit)) : empty("Nenhuma execução com esse filtro."));
}

// The whole row opens the run. The button on the title keeps it reachable by keyboard; its click bubbles to the row.
function runTable(runs) {
  const cost = (r) => (r.review?.usd == null ? "" : usd.format(r.review.usd));
  return el("div", { class: "scroll runs" }, el("table", {},
    el("thead", {}, el("tr", {}, ["Pull request", "Repositório", "Resultado", "Quando", "Duração", "Achados", "Custo", ""]
      .map((h) => el("th", { class: ["Duração", "Achados", "Custo"].includes(h) ? "num" : "" }, h)))),
    el("tbody", {}, runs.map((r) => {
      const name = [el("span", { class: "pr" }, r.pr ? `#${r.pr}` : ""), r.title || r.branch || "Execução"];
      return el("tr", { class: r.id ? "open" : "", onclick: r.id ? () => openRun(r) : null },
        el("td", { class: "name" }, r.id ? el("button", { type: "button", class: "plain" }, name) : name),
        el("td", { class: "repo-name" }, r.repo), el("td", { class: "result" }, runBadge(r)), el("td", { class: "when" }, when(r.at)),
        el("td", { class: "num extra" }, r.seconds == null ? "" : duration(r.seconds)),
        el("td", { class: "num extra" }, r.review?.findings == null ? "" : number(r.review.findings)),
        el("td", { class: "num extra" }, cost(r)), el("td", { class: "go" }, r.id ? icon("chevron") : null));
    }))));
}

function findingCard(item, ...extra) {
  return el("div", { class: "finding" },
    el("div", { class: "title" }, el("b", {}, item.title), severity(item.severity)),
    item.path ? el("code", {}, item.path + (item.line ? `:${item.line}` : "")) : null, ...extra);
}

async function openRun(run) {
  const box = $("run-detail");
  const close = el("button", { type: "button", onclick: () => $("run-dialog").close() }, "Fechar");
  const head = [el("div", { class: "title" }, el("h2", { id: "run-title" }, run.pr ? `#${run.pr} ${run.title || ""}` : run.title || "Execução"), close),
    el("p", { class: "meta" }, el("span", {}, run.repo), el("span", {}, when(run.at)))];
  const review = run.review;
  const summary = el("dl", { class: "facts" }, factList([["resultado", runBadge(run)], ["duração", duration(run.seconds)],
    ["modelo", review?.model], ["tempo da revisão", review?.seconds == null ? null : duration(review.seconds)],
    ["custo estimado", review?.usd == null ? null : usd.format(review.usd)]].filter(([, value]) => value)));
  const actions = el("div", { class: "tools" }, run.url ? link(run.url, "Abrir no GitHub ↗") : null,
    run.state === "running" ? null : el("button", { type: "button", onclick: () => { $("run-dialog").close(); evaluateRun(run); } }, "Avaliar respostas"));
  box.replaceChildren(...head, summary, actions, el("p", { class: "status" }, "Carregando…"));
  if (!$("run-dialog").open) $("run-dialog").showModal();
  activity.open = run.id;
  let data;
  try {
    data = await api("/api/run?" + new URLSearchParams({ repo: run.repo, id: run.id }));
  } catch (error) {
    if (activity.open === run.id) box.replaceChildren(...head, summary, actions, el("p", { class: "status error" }, error.message));
    return;
  }
  if (activity.open !== run.id) return;
  const parts = [];
  if (data.issues.length) {
    parts.push(el("h3", {}, "O que deu errado"), ...data.issues.map((i) => el("div", { class: "finding" },
      i.job ? el("small", {}, [i.job, i.step].filter(Boolean).join(" / ")) : null, el("p", { class: "message" }, i.message))),
    el("button", { type: "button", onclick: () => { $("run-dialog").close(); showTab("errors"); } }, "Ver prompt de correção em Erros"));
  }
  const report = data.report;
  parts.push(el("h3", {}, "Achados"));
  if (!report) parts.push(empty("Esta execução não guardou o relatório, ou ele já expirou (7 dias por padrão)."));
  else if (report.skipped) parts.push(empty(`Revisão pulada: ${report.skipped}`));
  else if (!report.findings.length) parts.push(empty("Nenhum achado nesta execução."));
  else parts.push(...report.findings.map((f) => findingCard(f, el("p", {}, f.text))));
  if (data.jobs.length) {
    parts.push(el("h3", {}, "Jobs"), el("ul", {}, data.jobs.map((j) => el("li", { class: "meta" }, link(j.url, j.name),
    el("span", {}, JOB_STATES[j.conclusion] || j.conclusion || "Em andamento"), el("span", {}, duration(j.seconds))))));
  }
  box.replaceChildren(...head, summary, actions, ...parts);
}

// --- Errors ---------------------------------------------------------------------------------

function selectError(id) {
  activity.error = id;
  renderErrors();
}

function errorDetail(error) {
  const prompt = el("textarea", { rows: 16, spellcheck: false, oninput: (e) => activity.prompts.set(error.id, e.target.value) });
  prompt.value = activity.prompts.get(error.id) ?? error.prompt;
  return [el("h2", {}, error.title),
    el("p", { class: "meta" }, el("span", {}, error.repo), el("span", {}, times(error.count)), el("span", {}, `Última em ${when(error.last)}`)),
    el("p", { class: "lead" }, error.cause),
    toolButtons(() => prompt.value.trim(), () => error.repo, true),
    el("h3", {}, "Mensagem do CI"), el("p", { class: "message" }, error.message),
    el("label", { class: "prompt" }, "Prompt de correção", prompt),
    el("h3", {}, "Execuções afetadas"), el("ul", { class: "affected" }, error.runs.map((r) => {
      const run = activity.runs.find((other) => r.id && other.id === r.id && other.repo === error.repo);
      const name = [el("span", { class: "pr" }, r.pr ? `#${r.pr}` : ""), run?.title || (r.pr ? "Pull request" : `Execução ${r.id || ""}`)];
      const row = [el("span", { class: "grow" }, name), el("span", { class: "when" }, when(r.at))];
      return el("li", {}, run ? el("button", { type: "button", class: "plain", onclick: () => openRun(run) }, row, icon("chevron"))
        : r.url ? el("a", { class: "plain", href: r.url, target: "_blank", rel: "noopener noreferrer" }, row, "↗") : el("div", { class: "plain" }, row));
    }))];
}

function errorItem(error, selected) {
  return el("button", { type: "button", class: `item ${selected ? "active" : ""}`, "aria-pressed": String(selected), onclick: () => {
    selectError(error.id);
    document.querySelector("#errors-list .active")?.focus({ preventScroll: true });
    if (window.matchMedia("(max-width: 900px)").matches) $("error-detail").scrollIntoView();
  } }, el("b", {}, error.title), el("span", { class: "meta" }, el("span", {}, error.repo), el("span", {}, when(error.last).slice(0, 5))));
}

function renderErrors() {
  const data = activity.errors;
  if (!data) return;
  const active = data.errors.filter((e) => e.active), gone = data.errors.filter((e) => !e.active);
  $("errors-badge").textContent = active.length;
  $("errors-badge").hidden = !active.length;
  const none = data.finished ? "Nenhum erro nas execuções do período." : "Nenhuma execução concluída no período.";
  status("errors-status", [data.errors.length ? "" : none, data.telemetry_error ? `Sem a telemetria: ${data.telemetry_error}.` : "",
    data.finished > data.inspected ? `Li ${data.inspected} das ${data.finished} execuções concluídas no período.` : ""].filter(Boolean).join(" "));
  const current = data.errors.find((e) => e.id === activity.error) || data.errors[0];
  $("errors-split").hidden = !current;
  if (current) {
    $("errors-list").replaceChildren(...[["Falhando agora", active], ["Não voltaram", gone]].filter(([, list]) => list.length)
      .flatMap(([label, list]) => [el("h2", {}, label), ...list.map((e) => errorItem(e, e === current))]));
    $("error-detail").replaceChildren(...errorDetail(current));
  }
  $("attention").replaceChildren(...(active.length ? active.slice(0, 3).map((e, i) => el("div", { class: "alert" }, icon("alert"),
    el("div", { class: "grow" }, el("h2", {}, e.title), el("p", { class: "hint" }, `${e.repo} falhou ${times(e.count)}, a última em ${when(e.last)}.`)),
    el("button", { type: "button", class: i ? "" : "primary", "aria-label": `Corrigir: ${e.title}`,
      onclick: () => { selectError(e.id); showTab("errors"); } }, "Corrigir")))
    : [notice(data.finished ? "Nenhum erro ativo: a última execução de cada repositório passou."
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
        el("p", { class: "meta" }, el("span", {}, result.judge), el("span", {}, origin), el("span", {}, duration(result.seconds)),
          result.input_tokens == null ? null : el("span", {}, `${number(result.input_tokens + (result.output_tokens || 0))} tokens`)))),
    el("p", {}, result.summary),
    result.total > result.items.length ? el("p", { class: "hint" }, `Avaliei ${result.items.length} de ${result.total} achados.`) : null,
    result.omitted_files ? el("p", { class: "hint" }, `${result.omitted_files} arquivo(s) ficaram fora do diff enviado (tamanho, binário ou caminho sensível).`) : null,
    result.items.length ? null : empty("A revisão não tinha achados; a IA conferiu só o que faltou."),
    result.items.map((item) => {
      const [label, kind] = VERDICTS[item.verdict] || ["Sem avaliação", "skipped"];
      return findingCard(item, el("p", { class: "row" }, badge(label, kind),
        item.usefulness == null ? null : el("span", {}, `utilidade ${item.usefulness} de 5`), fit[item.severity_fit] ? el("span", {}, fit[item.severity_fit]) : null),
      el("p", {}, item.reason));
    }),
    result.missed.length ? [el("h3", {}, "Pode ter faltado"), result.missed.map((m) => findingCard(m, el("p", {}, m.reason)))] : null);
}

function renderEvaluations() {
  const past = stored("evaluations", []);
  $("e-history").replaceChildren(...(past.length ? [...past.map((entry) => el("details", { class: "past" },
    el("summary", {}, el("span", { class: "meta" }, el("span", {}, when(entry.at)), el("span", {}, entry.result.repo ? `${entry.result.repo} #${entry.result.pr ?? "?"}` : "Texto colado"),
      el("span", {}, `nota ${entry.result.score ?? "—"}`), el("span", {}, entry.result.judge))),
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
  $("m-refresh").append(icon("refresh"));
  $("run-search").addEventListener("input", () => { activity.limit = PAGE; renderRuns(); });
  $("runs-more").addEventListener("click", () => { activity.limit += PAGE; renderRuns(); });
  new ResizeObserver(renderChart).observe($("daily-chart"));
  const closeMenus = (keep) => { for (const menu of document.querySelectorAll(".menu[open]")) if (!menu.contains(keep)) menu.open = false; };
  document.addEventListener("click", (e) => closeMenus(e.target));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenus(null); });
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
