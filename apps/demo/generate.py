"""Sample answers of the panel API for the apps' demo mode and tests.

The data is made up, but the answers come from the real panel code with a fake GitHub and a fake PostHog, so the apps
are tested against the format the panel really sends. Run `python apps/demo/generate.py` after changing the API.
`python apps/demo/generate.py --serve 8787` serves the same data as a panel; host names after the port are accepted too.
"""
import base64
import hashlib
import io
import json
from pathlib import Path
import sys
from urllib.parse import unquote
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from codemurphy import panel  # noqa: E402
from codemurphy.http import RequestError  # noqa: E402
from codemurphy.panel_api import GitHubClient  # noqa: E402
from codemurphy.providers import Reply  # noqa: E402

OUTPUT = ROOT / "apps/CodeMurphyKit/Sources/CodeMurphyKit/Demo"
PAYMENTS, WEB = "acme/payments", "acme/web"
MODEL = "deepseek-v4.1-flash"
KEY_ERROR = "deepseek: 4/4 model requests failed (HTTP 401). The review is incomplete."
TOKENS_ERROR = "deepseek: 1/6 model requests failed (empty response content). The review is incomplete."
# (UTC start, repo, PR, title, conclusion, seconds, publication, findings, US$, error)
RUNS = [
    ("2026-12-23T16:41:00Z", PAYMENTS, 120, "Trocar o cliente de cobrança", "failure", 38, None, None, None, KEY_ERROR),
    ("2026-12-22T21:20:00Z", WEB, 88, "Filtrar pedidos por status", "success", 92, "APPROVE", 0, 0.01, None),
    ("2026-12-22T19:05:00Z", PAYMENTS, 119, "Paginar o extrato de transações", "success", 131, "REQUEST_CHANGES", 3, 0.02, None),
    ("2026-12-22T14:48:00Z", PAYMENTS, 120, "Trocar o cliente de cobrança", "failure", 41, None, None, None, KEY_ERROR),
    ("2026-12-21T20:33:00Z", WEB, 87, "Salvar o carrinho entre sessões", "success", 114, "REQUEST_CHANGES", 2, 0.01, None),
    ("2026-12-20T22:10:00Z", PAYMENTS, 118, "Registrar estorno parcial", "success", 107, "APPROVE", 1, 0.01, None),
    ("2026-12-20T18:41:00Z", PAYMENTS, 117, "Migrar recibos para o novo layout", "failure", 182, None, None, None, TOKENS_ERROR),
    ("2026-12-19T17:26:00Z", WEB, 86, "Atualizar dependências do checkout", "success", 118, "APPROVE", 0, 0.01, None),
    ("2026-12-18T18:12:00Z", PAYMENTS, 116, "Validar o CNPJ do recebedor", "success", 124, "APPROVE", 2, 0.01, None),
    ("2026-12-18T13:30:00Z", WEB, 85, "Mostrar o frete antes do login", "success", 97, "APPROVE", 1, 0.01, None),
    ("2026-12-17T19:02:00Z", PAYMENTS, 115, "Expirar links de pagamento", "success", 121, "REQUEST_CHANGES", 4, 0.02, None),
    ("2026-12-17T14:15:00Z", WEB, 84, "Corrigir o total com cupom", "cancelled", 20, None, None, None, None),
    ("2026-12-16T18:44:00Z", WEB, 84, "Corrigir o total com cupom", "success", 88, "APPROVE", 0, 0.01, None),
    ("2026-12-15T17:20:00Z", PAYMENTS, 114, "Separar taxas no recibo", "success", 136, "REQUEST_CHANGES", 3, 0.02, None),
    ("2026-12-14T13:05:00Z", WEB, 83, "Trocar o seletor de parcelas", "skipped", 4, None, None, None, None),
    ("2026-12-13T19:51:00Z", PAYMENTS, 113, "Reprocessar webhooks perdidos", "success", 142, "REQUEST_CHANGES", 5, 0.02, None),
    ("2026-12-12T00:41:00Z", WEB, 82, "Ler o workflow da branch base", "startup_failure", 1, None, None, None, None),
    ("2026-12-11T16:18:00Z", WEB, 82, "Ler o workflow da branch base", "success", 90, "APPROVE", 0, 0.01, None),
    ("2026-12-09T18:35:00Z", PAYMENTS, 112, "Conciliar o lote diário", "success", 128, "REQUEST_CHANGES", 2, 0.02, None),
    ("2026-12-07T15:22:00Z", WEB, 81, "Remover o carrossel da home", "success", 74, "APPROVE", 0, 0.01, None),
    ("2026-12-04T20:09:00Z", PAYMENTS, 111, "Arredondar juros pelo meio par", "success", 119, "APPROVE", 1, 0.01, None),
    ("2026-12-01T17:47:00Z", WEB, 80, "Guardar o endereço padrão", "success", 101, "REQUEST_CHANGES", 2, 0.01, None),
    ("2026-11-28T14:28:00Z", PAYMENTS, 110, "Limitar tentativas de cobrança", "success", 126, "REQUEST_CHANGES", 3, 0.02, None),
]
FINDINGS = [
    {"path": "src/statement/pagination.ts", "line": 42, "severity": "high", "title": "A última página vem vazia",
     "detail": "Quando o total é múltiplo de 50, o cálculo cria uma página a mais e o cliente recebe uma lista vazia.",
     "suggestion": "Use Math.ceil(total / size) e trate o total zero.", "evidence": "const pages = Math.floor(total / size) + 1;"},
    {"path": "src/statement/repository.ts", "line": 88, "severity": "medium", "title": "Uma consulta por transação dentro do laço",
     "detail": "Um extrato com 50 transações faz 51 consultas.",
     "suggestion": "Busque os recebedores de uma vez, por lista de ids.", "evidence": "await payees.find(tx.payeeId)"},
    {"path": "src/statement/route.ts", "line": 19, "severity": "low", "title": "Cursor inválido devolve erro 500",
     "detail": "O cursor da URL é decodificado sem validação.",
     "suggestion": "Responda 400 quando ele não puder ser lido.", "evidence": "decodeCursor(req.query.cursor)"},
]
CONFIG = {
    "models": [
        {"id": "deepseek", "provider": "openrouter", "model": "deepseek/" + MODEL, "api_key_env": "OPENROUTER_API_KEY",
         "max_output_tokens": 32000, "reasoning_effort": "low", "input_usd_per_million": 0.14, "output_usd_per_million": 0.28},
        {"id": "verificador", "provider": "anthropic", "model": "claude-haiku-5-5", "api_key_env": "ANTHROPIC_API_KEY",
         "max_output_tokens": 8000},
    ],
    "primary": "deepseek",
    "review": {"language": "pt-BR", "verify_with": "verificador", "min_severity": "medium", "max_comments": 5},
}
VERDICT = {"items": [
    {"id": "F1", "verdict": "correct", "usefulness": 5, "severity": "ok", "reason": "O cálculo soma uma página mesmo sem resto."},
    {"id": "F2", "verdict": "correct", "usefulness": 4, "severity": "ok", "reason": "O laço consulta um recebedor por vez."},
    {"id": "F3", "verdict": "partial", "usefulness": 3, "severity": "too_low", "reason": "O erro acontece, mas o framework já devolve 400 em um dos casos."},
], "missed": [{"path": "src/statement/route.ts", "line": 31, "title": "Falta conferir o dono do extrato",
               "reason": "A rota lê o extrato só pelo id recebido na URL."}],
    "summary": "Revisão boa: os dois achados mais graves estão certos e bem localizados."}
SHAS = {(repo, pr): hashlib.sha1(f"{repo}{pr}".encode()).hexdigest() for _, repo, pr, *_ in RUNS}
IDS = {1000 - index: entry for index, entry in enumerate(RUNS)}


def _later(start, seconds):
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(start.replace("Z", "+00:00")) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _raw(number):
    start, repo, pr, title, conclusion, seconds, *_ = IDS[number]
    return {"id": number, "event": "pull_request", "status": "completed", "conclusion": conclusion, "run_attempt": 1,
            "created_at": start, "run_started_at": start, "updated_at": _later(start, seconds), "head_sha": SHAS[repo, pr],
            "head_branch": f"feature/{pr}", "pull_requests": [], "display_title": title,
            "path": ".github/workflows/codemurphy.yml"}


def github(url, *, method="GET", **kwargs):
    path = unquote(url.removeprefix("https://api.github.com")).split("?")[0]
    parts = path.split("/")
    repo, rest = "/".join(parts[2:4]), "/".join(parts[4:])
    if method != "GET":  # Opening a pull request: nothing is stored.
        return {"number": 121, "html_url": f"https://github.com/{repo}/pull/121"} if rest == "pulls" else {}
    mine = [number for number, entry in IDS.items() if entry[1] == repo]
    if rest == "":
        return {"default_branch": "main"}
    if rest == "actions/workflows/codemurphy.yml/runs":
        return {"total_count": len(mine), "workflow_runs": [_raw(n) for n in mine]}
    if rest == "pulls":
        return [{"number": pr, "title": title, "html_url": f"https://github.com/{repo}/pull/{pr}",
                 "head": {"sha": SHAS[repo, pr], "ref": f"feature/{pr}"}}
                for (_, r, pr, title, *_) in RUNS if r == repo]
    if rest.startswith("git/ref/"):
        return {"object": {"sha": "d" * 40}}
    if rest.startswith("contents/"):
        return {"sha": "c" * 40, "content": base64.b64encode(json.dumps(CONFIG).encode()).decode()}
    if rest in ("actions/secrets/OPENROUTER_API_KEY", "actions/secrets/CODEMURPHY_APP_PRIVATE_KEY",
                "actions/variables/CODEMURPHY_APP_CLIENT_ID"):
        return {"name": parts[-1]}
    if rest.startswith("compare/"):
        return {"files": [{"filename": f["path"], "patch": f"@@ -1 +{f['line']} @@\n+{f['evidence']}"} for f in FINDINGS]}
    if rest.startswith("actions/runs/"):
        number = int(parts[6])
        _, _, pr, _, conclusion, seconds, *_ = IDS[number]
        raw = _raw(number)
        if rest.endswith("/artifacts"):
            return {"artifacts": [{"id": number, "name": f"codemurphy-pr-{pr}", "expired": False}] if pr == 119 else []}
        if rest.endswith("/jobs"):
            return {"jobs": [] if conclusion == "startup_failure" else [
                {"id": number * 10, "name": "Model review", "conclusion": conclusion, "started_at": raw["created_at"],
                 "completed_at": raw["updated_at"], "steps": [{"name": "Review", "conclusion": conclusion}]}]}
        return raw
    if rest.startswith("check-runs/"):
        message = IDS[int(parts[5]) // 10][-1]
        return [{"message": message, "annotation_level": "failure", "title": "CodeMurphy"}] if message else []
    raise RequestError("HTTP 404", 404)


def fetch(url, headers):
    report = {"schema": 1, "findings": FINDINGS, "warnings": [],
              "source": {"kind": "github", "repo": PAYMENTS, "pr": 119, "base": "b" * 40, "head": SHAS[PAYMENTS, 119]}}
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr("review.json", json.dumps(report))
    return 200, None, raw.getvalue()


def posthog(url, *, body=None, **kwargs):
    query = body["query"]["query"]
    reviewed = [(n, e) for n, e in IDS.items() if e[6]]
    if "AS detail" in query:
        return {"columns": ["run_id", "repo", "pr", "timestamp", "model", "detail"], "results": []}
    if "AS run_id" in query:
        return {"columns": ["run_id", "repo", "pr", "timestamp", "publication", "model", "seconds", "usd", "findings", "outcome"],
                "results": [[str(n), e[1], e[2], e[0], e[6], MODEL, e[5] - 12.5, e[8], e[7], "ok"] for n, e in reviewed]}
    if "GROUP BY model" in query:
        return {"columns": ["model", "role", "runs", "failure_pct", "p50_seconds", "p90_seconds", "p95_seconds",
                            "input_tokens", "output_tokens", "usd", "findings"],
                "results": [[MODEL, "primary", len(reviewed), 0.8, 96.2, 128.4, 133.0, 1840000, 212000,
                             round(sum(e[8] for _, e in reviewed), 4), sum(e[7] for _, e in reviewed)]]}
    return {"columns": ["runs", "p50_seconds", "p90_seconds", "p95_seconds", "usd", "tokens", "findings",
                        "incomplete_pct", "prepared_pct", "checked", "confirmed"],
            "results": [[len(reviewed), 101.5, 131.0, 136.0, round(sum(e[8] for _, e in reviewed), 4), 2052000,
                         sum(e[7] for _, e in reviewed), 0, 99.2, 34, 29]]}


def judge(model, system, data, timeout, **kwargs):
    return Reply(json.dumps(VERDICT), 5200, 640, resolved_model="claude-opus-5-6")


def demo_panel(port=8787):
    settings = panel.load_settings({"repos": [PAYMENTS, WEB], "posthog": {"project_id": 1}, "port": port})
    return panel.Panel(settings, github=GitHubClient("demo", github, fetch), posthog_token="demo", metrics_request=posthog,
                       judge=judge, judge_keys={"ANTHROPIC_API_KEY": "demo-key"}, install_secrets={})


def build():
    """{file name: answer} for every endpoint the apps read."""
    app = demo_panel()
    answers = {
        "state": app.get("/api/state", {}), "runs": app.get("/api/runs", {}), "errors": app.get("/api/errors", {}),
        "metrics": app.get("/api/metrics", {}), "judges": app.get("/api/evaluate/options", {}),
        "config": app.get("/api/config", {"repo": [PAYMENTS]}),
        "run-reviewed": app.get("/api/run", {"repo": [PAYMENTS], "id": ["998"]}),
        "run-failed": app.get("/api/run", {"repo": [PAYMENTS], "id": ["1000"]}),
        "evaluation": app.post("/api/evaluate", {"target": {"repo": PAYMENTS, "pr": 119, "run": 998},
                                                 "judge": {"preset": next(iter(app.evaluator.options()["judges"]))}}),
    }
    answers["state"]["version"] = "demo"
    answers["evaluation"]["seconds"] = 41.3
    return answers


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:  # A panel over HTTP with the same data, for LivePanelTests.
        demo = demo_panel(int(sys.argv[2]) if len(sys.argv) > 2 else 8787)
        demo.settings["allowed_hosts"] = sys.argv[3:]
        panel.serve(demo.settings, demo)
        sys.exit()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, answer in build().items():
        (OUTPUT / f"{name}.json").write_text(json.dumps(answer, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(name)
