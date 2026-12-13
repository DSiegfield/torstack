# Torstack no Windows

No Linux a stack é nativa (units systemd). No Windows, os três serviços correm em **Docker** e a app corre **nativa** (tem de abrir o mpv, a pasta e mostrar notificações).

| Peça | Onde | Porta |
|---|---|---|
| qBittorrent (`lscr.io/linuxserver/qbittorrent`) | container `torstack-qbittorrent` | 127.0.0.1:8080, 6881 tcp/udp (peers) |
| Jackett (`lscr.io/linuxserver/jackett`) | container `torstack-jackett` | 127.0.0.1:9117 |
| Byparr (`ghcr.io/thephaseless/byparr`) | container `torstack-byparr` | 127.0.0.1:8191 |
| app (`torstack_app.py`) | `pythonw` do `.venv` | 127.0.0.1:8099 |

## Pastas (`TORSTACK_ROOT`, por defeito `D:\Torstack`)

```
D:\Torstack\
  Downloads\  Filmes\  Séries\      o qBittorrent vê isto como /data
  config\qbittorrent\  config\jackett\
  app\  app.toml, app.log, watch.jsonl, prefs.json, cache\
```

A app traduz os caminhos do qBittorrent (`/data/...` ↔ `D:/Torstack/...`, secção `[paths]` do `app.toml`) e reescreve os links do proxy do Jackett para `http://jackett:9117` (`[qbittorrent] jackett_url`), porque dentro do container `127.0.0.1` é o próprio qBittorrent.

## Precisa de

- Docker Desktop (o disco do WSL já está em `D:\Docker\wsl`).
- `uv` e Python 3.13 (`uv python install 3.13`), mpv e ffmpeg no PATH. O `torstack.ps1` cria o `.venv` e instala as dependências (`uv.lock`).
- Opcional: `uv tool install ffsubsync` (acertar legendas ao áudio).

## Uso

```powershell
D:\Work\torstack-app\tools\torstack.ps1 setup    # 1.ª vez: pastas, app.toml, password do qBittorrent, Byparr e indexers
D:\Work\torstack-app\tools\torstack.ps1 install  # atalhos "Torstack" e "Torstack - desligar" no Menu Iniciar
D:\Work\torstack-app\tools\torstack.ps1 open     # liga tudo e abre http://localhost:8099
D:\Work\torstack-app\tools\torstack.ps1 off      # para a app e os containers
D:\Work\torstack-app\tools\torstack.ps1 status
D:\Work\torstack-app\tools\torstack.ps1 logs
```

Nada arranca com o Windows. O `off` não desliga o Docker Desktop (pode haver outros containers).

Chaves das legendas e do TMDB: preencher `D:\Torstack\app\app.toml` (ver `app.example.toml`).

## Segurança

- Um torrent entra parado (etiqueta `torstack-verificar`) e só arranca se a lista de ficheiros passar. Com `.lnk`, `.exe`, extensões escondidas ou arquivos num "filme", fica bloqueado (`torstack-bloqueado`) e a página pergunta o que fazer.
- No fim, antes de arrumar: ficheiros disfarçados (um zip chamado `Cover.jpg`) e o Defender (`[safety] antivirus`).
- A app liga os "Excluded file names" do qBittorrent com as extensões executáveis, por isso também vale para torrents adicionados na WebUI dele.

## Saúde

- No topo da página: estado real do qBittorrent, espaço no disco (a contar com o que falta descarregar), Jackett e Byparr.
- Uma fonte que falhe várias vezes seguidas fica em pausa: 5 min, 15 min, 1 h, 3 h… até 24 h. "testar já" pesquisa nela na mesma, e um sucesso acaba com a pausa. Se o Jackett ou o Byparr estiverem em baixo, não conta.
- O histórico (30 dias) fica em `D:\Torstack\app\health.db`; pode apagar-se.
- "porta fechada" no qBittorrent é normal atrás do NAT do Docker (ver Notas).

## Notas

- qBittorrent: `admin` / `adminadmin`. Se o setup não conseguir entrar, a password temporária está em `docker logs torstack-qbittorrent`.
- 1337x e EZTV passam pelo Byparr: a 1.ª pesquisa pode levar 1 minuto. O Jackett espera até 120 s (`FlareSolverrMaxTimeout`).
- A escrita no `D:` passa pela ponte do WSL2: é mais lenta do que um qBittorrent nativo. Se for um problema, instala o qBittorrent nativo e apaga a secção `[paths]` e o `jackett_url` do `app.toml`.
- Peers: a porta 6881 está atrás do NAT do Docker e do router (sem UPnP). Funciona, só com menos ligações.

## Linux

A app precisa do `.venv`. Uma vez, na pasta do repo:

```bash
uv sync --no-dev --frozen
systemctl --user edit --full torstack-app.service   # ExecStart=<repo>/.venv/bin/python <repo>/torstack_app.py
systemctl --user restart torstack-app.service
```

Depois de um `git pull` que mexa no `uv.lock`, repetir o `uv sync`.

## Código

FastAPI no servidor, Datastar na página (`torstack/web/static/vendor/`, sem CDN). Cada página aberta tem um stream (`/events`): os botões fazem um POST, o servidor muda o estado e o stream manda o HTML do que mudou.

```
torstack/
  net, names, platform       pedidos HTTP, ler nomes de releases, o que muda entre Windows e Linux
  config, health, videos     app.toml, histórico das fontes
  search/ subtitles/ library/ player/ downloads/    um serviço por pasta; não sabem que há uma página
  app.py                     cria e liga os serviços
  web/
    routes/                  um botão = uma rota
    panels/                  o estado de cada vista
    templates/ static/       o HTML e o CSS de cada vista
```

Os testes obrigam a duas regras: ninguém importa de uma camada acima, e nenhum ficheiro passa das 400 linhas.

```bash
uv run python -m unittest
uv run mypy . && uv run ruff check .
uv run --with playwright python -m tests.browser    # carrega em todos os botões, com serviços simulados
```
