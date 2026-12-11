"""Create the CodeMurphy analysis dashboard in a PostHog project from the opt-in telemetry events."""
import json
import os
import sys
from urllib.parse import urlsplit

from .config import ConfigError
from .http import RequestError, json_request
from .telemetry import ERROR_EVENT, MODEL_EVENT, REVIEW_EVENT, SKIPPED_EVENT

TOKEN_ENV = "POSTHOG_PERSONAL_API_KEY"
DEFAULT_HOST = "https://us.posthog.com"
DASHBOARD_NAME = "CodeMurphy — revisões"
_DATE_RANGE = {"date_from": "-30d"}


def _series(event, math="total", prop=None, name=None):
    node = {"kind": "EventsNode", "event": event, "name": event, "math": math}
    if prop:
        node["math_property"] = prop
    if name:
        node["custom_name"] = name
    return node


def _trend(series, *, display="ActionsLineGraph", breakdown=None, formula=None, interval="day"):
    source = {"kind": "TrendsQuery", "series": series, "interval": interval, "dateRange": _DATE_RANGE,
              "trendsFilter": {"display": display}}
    if formula:
        source["trendsFilter"]["formula"] = formula
    if breakdown:
        source["breakdownFilter"] = {"breakdown": breakdown, "breakdown_type": "event"}
    return {"kind": "InsightVizNode", "source": source}


def _table(sql):
    return {"kind": "DataTableNode", "source": {"kind": "HogQLQuery", "query": sql}}


_RECENT = f"""SELECT timestamp, properties.repo AS repo, properties.pr AS pr,
       properties.primary_model AS model, properties.incremental_mode AS incremental,
       round(toFloat(properties.duration_ms) / 1000, 1) AS seconds,
       properties.batches AS batches, properties.requests AS requests,
       properties.input_tokens AS input_tokens, properties.output_tokens AS output_tokens,
       properties.estimated_usd AS usd, properties.findings_total AS findings,
       properties.outcome AS outcome, properties.publication AS publication
FROM events WHERE event = '{REVIEW_EVENT}' AND timestamp > now() - INTERVAL 30 DAY
ORDER BY timestamp DESC LIMIT 100"""

_MODELS = f"""SELECT properties.model AS model, properties.role AS role, count() AS runs,
       sum(toFloat(properties.requests)) AS requests,
       round(100 * sum(toFloat(properties.failed_requests)) / greatest(sum(toFloat(properties.requests)), 1), 1)
           AS failure_pct,
       round(quantile(0.5)(toFloat(properties.wall_ms)) / 1000, 1) AS p50_seconds,
       round(quantile(0.9)(toFloat(properties.wall_ms)) / 1000, 1) AS p90_seconds,
       sum(toFloat(properties.input_tokens)) AS input_tokens,
       sum(toFloat(properties.output_tokens)) AS output_tokens,
       round(sum(toFloat(properties.estimated_usd)), 4) AS usd,
       sum(toFloat(properties.findings)) AS findings
FROM events WHERE event = '{MODEL_EVENT}' AND timestamp > now() - INTERVAL 30 DAY
GROUP BY model, role ORDER BY usd DESC"""

INSIGHTS = (
    ("Revisões (30 dias)", "Total de execuções concluídas.",
     _trend([_series(REVIEW_EVENT)], display="BoldNumber")),
    ("Duração mediana (ms)", "Tempo total da execução do CodeMurphy, do início ao relatório.",
     _trend([_series(REVIEW_EVENT, "median", "duration_ms")], display="BoldNumber")),
    ("Custo estimado (USD, 30 dias)", "Soma do custo estimado pelos preços configurados.",
     _trend([_series(REVIEW_EVENT, "sum", "estimated_usd")], display="BoldNumber")),
    ("Revisões por dia, por resultado", "ok, findings_gate (fail-on) ou incomplete (cobertura parcial/falha).",
     _trend([_series(REVIEW_EVENT)], display="ActionsBar", breakdown="outcome")),
    ("Duração da revisão: p50 e p90 (ms)", "Onde o tempo está indo ao longo dos dias.",
     _trend([_series(REVIEW_EVENT, "median", "duration_ms", "p50"),
             _series(REVIEW_EVENT, "p90", "duration_ms", "p90")])),
    ("Duração: incremental vs completa (ms)", "Efeito da revisão incremental no tempo médio.",
     _trend([_series(REVIEW_EVENT, "avg", "duration_ms")], breakdown="incremental_mode")),
    ("Duração por modelo principal (ms)", "Tempo médio por modelo.",
     _trend([_series(REVIEW_EVENT, "avg", "duration_ms")], display="ActionsBarValue", breakdown="primary_model")),
    ("Tamanho da revisão: lotes e linhas", "Lotes e linhas revisadas por execução, em média.",
     _trend([_series(REVIEW_EVENT, "avg", "batches", "lotes"),
             _series(REVIEW_EVENT, "avg", "reviewed_lines", "linhas revisadas")])),
    ("Custo por dia (USD)", "Estimado e faturado (quando o provedor informa).",
     _trend([_series(REVIEW_EVENT, "sum", "estimated_usd", "estimado"),
             _series(REVIEW_EVENT, "sum", "billed_usd", "faturado")])),
    ("Tokens por dia", "Entrada e saída somadas de todos os modelos.",
     _trend([_series(REVIEW_EVENT, "sum", "input_tokens", "entrada"),
             _series(REVIEW_EVENT, "sum", "output_tokens", "saída")])),
    ("Custo por modelo (USD)", "Inclui modelos sombra (compare) e o verificador.",
     _trend([_series(MODEL_EVENT, "sum", "estimated_usd")], display="ActionsBarValue", breakdown="model")),
    ("Latência p95 por modelo (ms)", "p95 das chamadas de cada modelo.",
     _trend([_series(MODEL_EVENT, "avg", "p95_latency_ms")], breakdown="model")),
    ("Falhas de chamada ao modelo (%)", "Requisições com erro sobre o total.",
     _trend([_series(MODEL_EVENT, "sum", "failed_requests"), _series(MODEL_EVENT, "sum", "requests")],
            formula="A / B * 100", breakdown="provider")),
    ("Findings por severidade", "Achados publicados por dia.",
     _trend([_series(REVIEW_EVENT, "sum", f"findings_{level}", level)
             for level in ("critical", "high", "medium", "low")], display="ActionsBar")),
    ("Custo por repositório (USD)", "Onde o gasto está concentrado.",
     _trend([_series(REVIEW_EVENT, "sum", "estimated_usd")], display="ActionsBarValue", breakdown="repo")),
    ("Erros e revisões puladas", "Erros por tipo e execuções puladas (já revisado, fork, sem mudanças).",
     _trend([_series(ERROR_EVENT, name="erros"), _series(SKIPPED_EVENT, name="puladas")], display="ActionsBar")),
    ("Modelos: custo, falhas e tempo", "Resumo por modelo e papel (primary/shadow/verifier).", _table(_MODELS)),
    ("Últimas execuções", "As 100 execuções mais recentes.", _table(_RECENT)),
)


def plan(name=DASHBOARD_NAME):
    return {"dashboard": {"name": name, "description":
                          "Execuções do CodeMurphy: tempo, custo, tokens, modelos e achados. "
                          "Gerado por `codemurphy posthog-dashboard`."},
            "insights": [{"name": title, "description": text, "query": query} for title, text, query in INSIGHTS]}


def _host(value):
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query:
        raise ConfigError("PostHog host must be an https URL without credentials")
    return value.rstrip("/")


def create(host, project_id, token, *, name=DASHBOARD_NAME, request=None):
    if not str(project_id).isdigit():
        raise ConfigError("--project-id must be the numeric PostHog project ID")
    base = f"{_host(host)}/api/projects/{project_id}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    spec = plan(name)
    request = request or json_request
    try:
        dashboard = request(f"{base}/dashboards/", method="POST", headers=headers, body=spec["dashboard"])
        ids = []
        for insight in spec["insights"]:
            created = request(f"{base}/insights/", method="POST", headers=headers,
                              body={**insight, "dashboards": [dashboard["id"]]})
            ids.append(created.get("id"))
    except RequestError as exc:
        raise ConfigError(f"PostHog API request failed ({exc})") from None
    return {"dashboard_id": dashboard["id"], "insights": len(ids),
            "url": f"{_host(host)}/project/{project_id}/dashboard/{dashboard['id']}"}


def _command(args):
    if args.dry_run:
        sys.stdout.write(json.dumps(plan(args.name), indent=2, ensure_ascii=False) + "\n")
        return 0
    token = os.getenv(TOKEN_ENV)
    if not token:
        raise ConfigError(f"Set {TOKEN_ENV} to a PostHog personal API key with dashboard:write and insight:write")
    result = create(args.host, args.project_id, token, name=args.name)
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


def add_command(sub):
    parser = sub.add_parser("posthog-dashboard", help="Create the CodeMurphy analysis dashboard in PostHog")
    parser.add_argument("--project-id", help="Numeric PostHog project ID")
    parser.add_argument("--host", default=os.getenv("POSTHOG_HOST") or DEFAULT_HOST,
                        help="PostHog app host, e.g. https://us.posthog.com or https://eu.posthog.com")
    parser.add_argument("--name", default=DASHBOARD_NAME)
    parser.add_argument("--dry-run", action="store_true", help="Print the dashboard definition without API calls")
    parser.set_defaults(handler=_command)
