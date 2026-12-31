"""Known causes of a run that failed or got no review: the panel explains them, and the notice on the PR names them."""
import re

# (pattern, kind, title, likely cause, title in English). First match wins. The panel and its prompt show the Portuguese
# texts. The notice on the PR shows the title, in its language, of the causes a model request can have: those with both.
_CAUSES = tuple((re.compile(pattern, re.IGNORECASE), *texts) for pattern, *texts in (
    (r"startup_failure", "workflow", "O workflow não iniciou",
     "O GitHub recusou o arquivo do workflow ou o gatilho antes de criar qualquer job. Em repositório público, "
     "pull_request_target é bloqueado; também pode ser YAML inválido ou uma Action não permitida.", None),
    (r"not accessible by integration|installation token|publication token", "permission", "Falta permissão ou o GitHub App",
     "O token do job não tem a permissão necessária, ou o GitHub App do CodeMurphy não está instalado ou configurado "
     "neste repositório.", None),
    (r"no active plan", "plan", "Sem plano ativo no provedor",
     "A conta do provedor de IA não tem assinatura ativa para este modelo: ela venceu, não renovou ou a chave é de outra "
     "conta. Renove a assinatura ou troque o provedor na configuração.", "no active plan with the provider"),
    (r"does not allow the region", "region", "Região do modelo não liberada no provedor",
     "O modelo roda em uma região que a conta do provedor de IA não permite. No OpenCode Go, libere Global em Settings › "
     "Privacy › Regions ou escolha outro modelo.", "the provider account does not allow the model's region"),
    (r"firewall in front of the provider", "firewall", "Chamada barrada pelo firewall do provedor",
     "A proteção na frente do provedor de IA barrou a chamada antes de ela chegar ao modelo, então a chave pode estar certa. "
     "Veja com o provedor se ele bloqueia o endereço do runner.", "blocked by the provider's firewall"),
    (r"HTTP 40[13]", "key", "Chave do provedor recusada",
     "A chave do provedor de IA no secret do repositório é inválida, foi revogada ou não tem acesso ao modelo "
     "(no OpenCode Go, também quando a assinatura não está ativa ou a conta não libera a região do modelo).",
     "the provider refused the key"),
    (r"secret is empty|Missing environment variable", "key", "Falta a chave do provedor",
     "O secret com a chave do provedor de IA está vazio ou não existe neste repositório.", "the provider key is missing"),
    (r"HTTP 4(?:00|22)", "request", "Pedido recusado pelo provedor",
     "O provedor de IA não aceitou o pedido, quase sempre por uma opção do modelo na configuração: veja json_schema, "
     "json_mode, reasoning_effort e max_output_tokens. Os modelos DeepSeek do OpenCode Go não aceitam json_schema nem "
     "json_mode.", "the provider refused the request"),
    (r"HTTP 402", "credits", "Sem créditos no provedor", "A conta do provedor de IA está sem saldo para este modelo.",
     "no credits left with the provider"),
    (r"HTTP 404", "model", "Modelo não encontrado", "O ID do modelo na configuração não existe mais neste provedor.",
     "model not found"),
    (r"HTTP 429", "rate", "Limite de uso do provedor", "O provedor recusou por excesso de requisições ou de cota.",
     "usage limit of the provider"),
    (r"empty response|returned no answer|output token limit", "tokens", "O modelo ficou sem tokens de saída",
     "O modelo gastou o limite de saída, em geral com raciocínio. Lotes menores (review.chunk_chars), mais "
     "max_output_tokens ou outro modelo costumam resolver.", "the model ran out of output tokens"),
    (r"HTTP 5\d\d", "provider", "Falha no provedor de IA", "O provedor respondeu com erro interno; pode ser passageiro.",
     "failure at the AI provider"),
    (r"deadline|timed_out|timeout|maximum execution time|Network or TLS", "time", "Tempo esgotado ou falha de rede",
     "A chamada ou o job passou do tempo limite, ou a rede do runner falhou.", "timeout or network failure"),
    (r"Malformed review JSON|Invalid (review|verification) envelope|Unrecognized provider response", "format",
     "Resposta do modelo fora do formato",
     "O modelo não devolveu o JSON esperado. json_schema ou json_mode, se o provedor aceitar, ou outro modelo costumam "
     "resolver.",
     "the model answered in another format"),
    (r"Partial coverage:", "coverage", "Parte do diff não foi verificada",
     "Linhas do PR ficaram fora da verificação: um arquivo grande demais, para o qual o GitHub não envia o patch "
     "(em geral um lockfile), ou um diff maior que os limites da revisão. Arquivo gerado entra em review.exclude, na "
     "configuração da branch base: mudar só no PR não tem efeito.", None),
    (r"No reviewable files:", "scope", "Nenhum arquivo do PR entra na revisão",
     "As regras review.include e review.exclude deixaram todos os arquivos alterados de fora, então o modelo não foi "
     "chamado. Se eles devem ser revisados, inclua os caminhos em review.include, na configuração da branch base: mudar "
     "só no PR não tem efeito.", None),
    (r"Approval withheld:", "unconfirmed", "Achado grave sem confirmação",
     "O segundo revisor não confirmou um achado alto ou crítico, então o CodeMurphy não aprovou o PR nem publicou uma revisão. "
     "Não é falha da execução: o aviso no PR e o resumo da execução dizem onde está o achado, para alguém decidir se ele procede.",
     None),
    (r"lost communication|runner has received a shutdown|no space left", "runner", "Falha no runner",
     "O runner caiu, ficou sem disco ou perdeu a conexão durante o job.", None),
))
UNKNOWN = ("other", "Erro na execução", "Causa ainda não identificada: comece pelos logs da execução.")


def diagnose(message):
    return next(((kind, title, cause) for pattern, kind, title, cause, _ in _CAUSES if pattern.search(message)), UNKNOWN)


def request_causes(errors, pt):
    """The known causes of the errors of model requests. The text of an unknown error is left out: it may quote the provider."""
    rows = [next((row for row in _CAUSES if row[0].search(error)), None) for error in errors]
    names = [title[0].lower() + title[1:] if pt else english for _, _, title, _, english in filter(None, rows) if english]
    return list(dict.fromkeys(names))
