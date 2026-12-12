# Painel do CodeMurphy

`codemurphy panel --config panel.json` serve um painel privado com duas abas:

- **Métricas**: revisões, duração p50/p90, custo, tokens, achados, taxa de
  incompletas, gráfico por dia, tabela por modelo e últimas execuções. Os
  números vêm do PostHog (telemetria opt-in, veja [telemetria](telemetry.md)).
- **Modelos**: edita o `.codemurphy.json` de cada repositório permitido
  (modelos, provedor, raciocínio, tokens, preços, modelo principal,
  verificador, severidade, confiança, comentários e idioma, ou o JSON
  completo). Ao salvar, o painel valida com as mesmas regras da Action e abre
  um PR. A mudança vale depois do merge, porque a Action só confia na
  configuração da branch de base.

O painel escuta só em loopback e foi feito para ficar atrás de uma rede
privada (no vps-infra: `tailscale serve`, só na tailnet). Ele recusa nomes de
host fora de `allowed_hosts` (DNS rebinding), exige um cabeçalho próprio em
todo POST (CSRF) e não aceita repositórios fora da lista.

## Configuração

```json
{
  "listen": "127.0.0.1",
  "port": 8787,
  "allowed_hosts": ["vps01", "vps01.tailnet-xxxx.ts.net"],
  "repos": ["RLM-IT/leadman"],
  "config_path": ".codemurphy.json",
  "posthog": {"host": "https://us.posthog.com", "project_id": 12345},
  "dashboard_url": "https://us.posthog.com/project/12345/dashboard/678"
}
```

Credenciais (nunca chegam à página), lidas de credenciais do systemd
(`LoadCredential`) ou do ambiente:

| Credencial systemd | Variável | Para quê |
| --- | --- | --- |
| `github-token` | `CODEMURPHY_PANEL_GITHUB_TOKEN` | Token fine-grained com *Contents* e *Pull requests* de leitura e escrita nos repositórios da lista |
| `posthog-key` | `POSTHOG_PERSONAL_API_KEY` | Personal API key do PostHog com `query:read` |

Sem o token do GitHub, a aba Modelos fica indisponível; sem o PostHog, a aba
Métricas avisa que não está configurada.
