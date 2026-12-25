# Apps do CodeMurphy para iOS e macOS

Um projeto Xcode com um só alvo para as duas plataformas (iOS 18 e macOS 15 ou mais novos). Os apps leem a mesma API
do [painel](../docs/panel.md): visão geral, execuções, erros, avaliação e modelos. A instalação em um repositório novo
continua no painel web; no Mac, **Instalar pela web** abre o painel.

| Pasta | O que tem |
| --- | --- |
| `CodeMurphyKit/` | Pacote Swift sem telas: cliente da API, contas, rótulos, edição do `.codemurphy.json` e avisos. Os testes também rodam no Linux |
| `App/` | Telas em SwiftUI |
| `Config/` | `Info.plist` e permissões do macOS |
| `demo/generate.py` | Gera os dados de exemplo com o código real do painel |

## Rodar

Abra `apps/CodeMurphy.xcodeproj`, escolha **My Mac** ou um simulador e rode. Para um iPhone de verdade, escolha antes o
seu time em *Signing & Capabilities*. Na primeira tela, informe o endereço do painel (por exemplo `http://vps01:6811`)
ou veja os dados de exemplo. `-demo YES` nos argumentos abre direto neles.

## Acesso

O painel não tem login: quem alcança o endereço usa tudo. O app não muda isso; ele só fala HTTP com nomes de máquina,
`*.ts.net`, `*.local` e IPs privados, e exige HTTPS para o resto. O iPhone precisa estar com o Tailscale ligado, e o nome usado
precisa estar em `allowed_hosts` do painel (IPs são sempre aceitos).

## Avisos

No Mac, o ícone na barra de menus consulta o painel a cada 5 minutos e avisa uma vez por erro novo, mesmo com a janela
fechada. No iPhone não há aviso com o app fechado: o painel não envia notificações push.

## Testes

```sh
cd apps/CodeMurphyKit && swift test                       # núcleo
python apps/demo/generate.py --serve 8787 &               # painel de verdade com dados de exemplo
CODEMURPHY_TEST_PANEL=http://127.0.0.1:8787 swift test    # inclui os testes por HTTP
```

`tests/test_apps_contract.py` roda com os testes do Python e falha quando uma resposta da API muda de formato. Se a
mudança for desejada, rode `python apps/demo/generate.py` e confira se os testes do pacote continuam passando.
