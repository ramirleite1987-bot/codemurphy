# Telemetria com PostHog e dashboard de análise

O CodeMurphy pode enviar métricas de cada execução para um projeto PostHog
seu. É **opt-in**: nada é enviado enquanto `CODEMURPHY_POSTHOG_KEY` (input
`posthog-api-key` da Action) estiver vazio. Com isso você acompanha quanto
tempo cada review leva, onde o tempo vai, quanto custa por modelo e por
repositório, a taxa de falha dos provedores e o efeito da revisão incremental.

## O que é enviado e o que nunca sai do runner

Enviado (só números e identificadores):

- repositório (`owner/nome`) e número do PR; em revisões locais, nem o nome da pasta;
- duração total da execução e tempo de cada modelo (p95, máximo, janela);
- lotes, arquivos e linhas revisadas/omitidas, cobertura parcial;
- tokens de entrada e saída, custo estimado e faturado, requisições e falhas;
- contagem de achados por severidade, achados determinísticos, verificação;
- `review_verdict` com `APPROVE` ou `REQUEST_CHANGES` apenas em novas decisões publicadas;
- modo (`primary`/`compare`/`static`), modo de revisão, revisão incremental
  (`off`, `full` ou `delta`) e resultado da publicação;
- mensagens curtas de erro do provedor (por exemplo `HTTP 429`), já mascaradas;
- IDs da execução no GitHub Actions (`GITHUB_RUN_ID`, evento, SO do runner).

Nunca enviado: código, linhas do diff, caminhos de arquivo, prompts, texto do
PR, títulos, detalhes ou evidências dos achados, SHAs de commit e mensagens de
exceções (só o tipo, por exemplo `GitHubError`). Os eventos usam
`$process_person_profile: false`, então não criam perfis de pessoa.

Uma falha no envio (rede, PostHog fora do ar) é ignorada: não altera o
relatório nem o código de saída. O envio usa um único POST em lote com
timeout de 5 segundos.

## Ativar na Action

1. No PostHog, abra **Project settings** e copie a *Project API key* (`phc_...`).
2. Cadastre-a como secret `POSTHOG_PROJECT_KEY` no repositório (ou na organização).
3. No workflow:

```yaml
      - uses: ramirleite1987-bot/codemurphy@<sha>
        with:
          # ...
          posthog-api-key: ${{ secrets.POSTHOG_PROJECT_KEY }}
          posthog-host: https://us.i.posthog.com   # ou https://eu.i.posthog.com
```

No CLI, exporte `CODEMURPHY_POSTHOG_KEY` (e opcionalmente
`CODEMURPHY_POSTHOG_HOST`). `CODEMURPHY_TELEMETRY=off` desliga o envio mesmo
com a chave definida. A chave é reservada: não pode ser usada como
`api_key_env` de um modelo.

## Eventos

| Evento | Quando | Propriedades principais |
| --- | --- | --- |
| `codemurphy review` | toda revisão concluída | `duration_ms`, `review_wall_ms`, `batches`, `reviewed_lines`, `reused_files`, `reused_lines`, `skipped_files`, `skipped_lines`, `input_tokens`, `output_tokens`, `estimated_usd`, `billed_usd`, `findings_total`, `findings_<severidade>`, `incremental_mode`, `outcome`, `publication`, `primary_model` |
| `codemurphy model run` | um por modelo (principal, sombra e verificador) | `reviewer`, `role`, `provider`, `model`, `requests`, `failed_requests`, `split_batches`, `extra_requests`, `repeated_requests`, `wall_ms`, `p95_latency_ms`, tokens, custo, `errors` |
| `codemurphy review skipped` | execução pulada (já revisado, fork, nada novo) | `reason`, `duration_ms` |
| `codemurphy review error` | erro operacional | `error_type`, `duration_ms` |

`outcome` é `ok`, `findings_gate` (achado atingiu `fail-on`) ou `incomplete`
(cobertura parcial ou falha de modelo).

`requests` conta lotes, mesmo os divididos por `review.split_batches`, e
`extra_requests` conta as chamadas além deles: planejamento, segunda rodada e
partes de lotes divididos. `repeated_requests` conta as chamadas que ficaram sem
resposta e ganharam uma segunda cópia. O que a primeira gastou não é conhecido, então
os totais de tokens e de custo desse modelo ficam vazios. `reused_*` são os arquivos e
as linhas que mantiveram o resultado de uma revisão anterior
(`review.reuse_unchanged`), e `skipped_*` os deixados de fora por `review.skip_files`.

## Criar o dashboard

O comando cria um dashboard com 18 painéis (KPIs, duração p50/p90,
incremental vs completa, custo e tokens por dia, custo e latência por modelo,
taxa de falha, achados por severidade, custo por repositório, erros, tabela
por modelo e últimas execuções).

1. Crie uma *personal API key* no PostHog com os escopos `dashboard:write` e
   `insight:write`.
2. Pegue o ID numérico do projeto (aparece na URL `/project/<id>`).
3. Rode:

```bash
export POSTHOG_PERSONAL_API_KEY=phx_...
codemurphy posthog-dashboard --project-id 12345 --host https://us.posthog.com
```

O comando imprime a URL do dashboard. Use `--dry-run` para ver a definição
sem chamar a API. Rodar de novo cria outro dashboard; apague o anterior se
quiser recriar.
