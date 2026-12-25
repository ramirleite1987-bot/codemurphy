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
seu time em *Signing & Capabilities*. Na primeira tela, informe o endereço do painel (por exemplo `https://vps01.sua-tailnet.ts.net:6811`)
ou veja os dados de exemplo. `-demo YES` nos argumentos abre direto neles.

## Acesso

O painel em si não tem login: quem alcança o endereço usa tudo. O app só fala HTTP com nomes de máquina, `*.ts.net`,
`*.local` e IPs privados, e exige HTTPS para o resto. O iPhone precisa estar com o Tailscale ligado, e o nome usado
precisa estar em `allowed_hosts` do painel (IPs são sempre aceitos).

Quando o painel está atrás do portão de passkey da VPS (role `passkey_gate` do `vps-infra`), o app abre `/_gate/app` no
navegador do sistema, a passkey é conferida lá e o navegador devolve ao app um código de uso único, que só ele consegue
trocar por uma sessão (PKCE). A sessão fica nos cookies do app e dura o que o portão definir (12 horas por padrão);
depois o app pede para entrar de novo. O portão precisa ter `callback_scheme: codemurphy` no app do painel.

## Avisos

No Mac, o ícone na barra de menus consulta o painel a cada 5 minutos e avisa uma vez por erro novo, mesmo com a janela
fechada. No iPhone não há aviso com o app fechado: o painel não envia notificações push.

## Testes

```sh
cd apps/CodeMurphyKit && swift test                       # núcleo
python apps/demo/generate.py --serve 8787 &               # painel de verdade com dados de exemplo
CODEMURPHY_TEST_PANEL=http://127.0.0.1:8787 swift test    # inclui os testes por HTTP
```

`LiveGateTests` confere o login contra um portão de verdade: `CODEMURPHY_TEST_GATE` tem o endereço HTTPS e
`CODEMURPHY_TEST_GATE_CODE` o código que a página `/_gate/app` devolve para o desafio que está no teste.

`tests/test_apps_contract.py` roda com os testes do Python e falha quando uma resposta da API muda de formato. Se a
mudança for desejada, rode `python apps/demo/generate.py` e confira se os testes do pacote continuam passando.
