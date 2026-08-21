# Deploy Always-On — Agente Nolan (Progresso da Infra)

> Companion do `agente-barbearia-nolan-plano.md` e do `agente-barbearia-revisao-seguranca.md`. Este documento cobre especificamente o processo de tirar o agente do local (ngrok) e colocar always-on numa VPS.

## Infraestrutura contratada

- **Provedor:** Hostinger (pagamento via PIX, sem cartão de crédito)
- **Plano:** VPS KVM 1 — 1 vCPU / 4GB RAM / 50GB NVMe
- **Datacenter:** Brasil (~11ms de latência)
- **IP público:** `<IP_DA_VPS>` (omitido por segurança neste documento público)
- **SO:** Ubuntu 24.04 LTS
- **Domínio:** `<seu-dominio>.online` — grátis por 1 ano via Hostinger (escolhido `.online` em vez de `.tech` pela renovação mais barata: ~R$197,99/ano vs ~R$331,99/ano)
- **Subdomínio público:** `n8n.<seu-dominio>.online` — registro DNS tipo A → `<IP_DA_VPS>`, confirmado propagado
- Descartado: Oracle Cloud Free Tier (exige cartão de crédito pra verificação de conta mesmo sendo gratuito — inviável sem cartão). Descartado também DokeHost (mais caro que Hostinger nos planos comparados).

## Hardening do servidor — ✅ concluído

- Sistema atualizado, timezone `America/Sao_Paulo`
- Usuário não-root `deploy` (sudo), SSH só por chave ed25519, root login desabilitado (`PermitRootLogin no`, `PasswordAuthentication no`) — testado e confirmado
- `fail2ban` instalado e ativo, jail do `sshd` confirmado habilitado e monitorando
- Firewall `UFW` ativo — só `22/tcp`, `80/tcp`, `443/tcp` liberadas, resto bloqueado (IPv4 e IPv6)
- `unattended-upgrades` configurado
- Docker Engine `29.7.2` + Compose plugin instalados, usuário `deploy` no grupo `docker`, testado (`docker run hello-world` OK)

## Rede e SSL — ✅ concluído

- `nginx` instalado, site padrão removido, vhost configurado pra `n8n.<seu-dominio>.online` fazendo proxy pra `127.0.0.1:5678`
- `certbot` (Let's Encrypt) emitiu certificado SSL pra `n8n.<seu-dominio>.online`, HTTPS ativo, renovação automática configurada (timer do systemd)

## Aplicação — ✅ subida no servidor

- Arquivos transferidos via `scp` pra `~/agente-barbearia/` (app/, docker-compose.yml, .env)
- `docker-compose.yml` reescrito e unificado:
  - `n8n` (imagem oficial `n8nio/n8n:latest`) — porta publicada só em `127.0.0.1:5678` (não exposta direto na internet, só via nginx)
  - `agente-barbearia` — **sem nenhuma porta publicada**, acessível só de dentro da rede docker interna (`agente_net`), pelo nome do serviço (`http://agente-barbearia:8000/...`)
  - Volume `n8n_data` criado pra persistir workflows/credenciais do N8N entre restarts
- `docker compose up -d --build` rodou com sucesso, os dois containers `Up`
- Logs da API confirmam boot limpo (`Application startup complete`, sem `RuntimeError` de env var faltando)

## ✅ Resolvido — tela de setup do N8N

- **Tela de setup do N8N exposta sem autenticação** (risco: bots varrendo logs de Certificate Transparency atrás de instâncias N8N recém-criadas sem dono). Conta de owner criada com sucesso — a tela de setup não existe mais, login agora obrigatório. Fechado.
- Nota lateral: ao acessar `https://n8n.<seu-dominio>.online` pela primeira vez, o Chrome mostrou aviso "Site perigoso" (Safe Browsing). Verificado no Google Transparency Report que o domínio **não** está na blocklist oficial ("Não há dados disponíveis") — é heurística de proteção em tempo real do Chrome por ser domínio muito novo + TLD `.online` de alto abuso, não um problema real de segurança da infra. Tende a normalizar sozinho em alguns dias; se persistir ou incomodar, considerar trocar de domínio (grátis, ~15min de trabalho: novo registro A + reemitir certbot + ajustar `docker-compose.yml`/nginx).

## ✅ Resolvido — ajustes rápidos de infra

- fail2ban: `/etc/fail2ban/jail.local` criado com `[sshd] enabled = true`, serviço reiniciado, jail confirmado ativo via `fail2ban-client status sshd` (`Currently failed: 0`, monitorando `sshd.service`)
- `.env` no servidor restrito com `chmod 600`
- `credentials.json` não usado removido do servidor (`rm ~/agente-barbearia/app/credentials.json`)

## Status geral (fim da sessão de 2026-08-18)

Infra do servidor, rede/SSL, aplicação rodando e todos os ajustes rápidos: **✅ concluídos**. Nada urgente/explorável em aberto agora — servidor seguro, API não exposta publicamente, N8N protegido por login.

## Pendente — próxima sessão, em ordem

1. ~~`agente.py`: AsyncAnthropic + await~~ — ✅ **feito em 2026-08-19**. Aplicado e verificado: `client = anthropic.AsyncAnthropic(...)`, `await client.messages.create(...)`. Achado extra durante a aplicação: `buscar_slots_livres()` (chamada síncrona ao Google Calendar) tinha o mesmo bug — também corrigida com `await run_in_threadpool(buscar_slots_livres)` (import `from starlette.concurrency import run_in_threadpool` adicionado).
2. ~~`clientes.py`: lock de arquivo + escrita atômica~~ — ✅ **feito em 2026-08-19**. `filelock` adicionado ao `requirements.txt`; `FileLock` envolvendo `buscar_cliente` e o read-modify-write completo de `salvar_historico`; escrita atômica via arquivo temporário + `os.replace()`; `encoding="utf-8"` explícito em ambas as funções de I/O.
3. ~~Hardening do `Dockerfile` do projeto~~ — ✅ **feito e no ar em 2026-08-20**. `Dockerfile`: usuário não-root (`appuser`), `HEALTHCHECK` batendo em `/docs`. `docker-compose.yml`: `mem_limit`/`cpus` nos dois serviços (`agente-barbearia`: 2g/1.0, `n8n`: 1g/0.5). Transferido, validado (`docker compose config`), build e `up -d` rodaram limpos — os dois containers `Started`, healthcheck ativo (`health: starting` → `healthy`), logs sem erro.
4. ~~Releitura completa do código em busca de vulnerabilidades (2026-08-19)~~ — ✅ **sem vulnerabilidades novas**. Único ponto anotado (não é vulnerabilidade, impacto desprezível): `clientes.py` usa `with lock:` (FileLock, bloqueante) dentro de funções chamadas por `agente.py` sem `await`/threadpool — mesma categoria de bug do Whisper/Claude, mas como é I/O de um JSON pequeno (microssegundos), não vale a pena mexer.
5. ~~Rate limit por IP → voltar pra `chat_id`~~ — ✅ **feito, transferido e no ar em 2026-08-20**. `get_chat_id` restaurada em `main.py`, `Limiter(key_func=get_chat_id)`. Rebuild limpo no servidor, `agente-barbearia` e `n8n` rodando.
6. ~~Recriar o workflow "Conversa" do N8N no servidor~~ — ✅ **feito e testado em 2026-08-20**. `Telegram Trigger` → `Switch` (texto/áudio) → rota texto: `HTTP Request` (`/mensagem`) → `Send a text message`; rota áudio: `Get a file` → `HTTP Request` (`/transcricao`) → `HTTP Request` (`/mensagem`) → `Send a text message`. Publicado e testado com mensagem real de texto e áudio — os dois funcionando.
   - **Bug encontrado e corrigido**: no node `Switch`, os `value1` das regras (`{{ $json.message.text }}` / `{{ $json.message.voice }}`) causavam erro de tipo ("Wrong type: object but expecting string") quando o campo não existia (ex: áudio não tem `message.text`). Corrigido forçando string sempre: regra "Texto" → `{{ $json.message.text || "" }}`; regra "Audio" → `{{ $json.message.voice ? "sim" : "" }}`.
7. ~~Trocar o webhook do Telegram~~ — ✅ **automático**. Publicar/ativar o workflow no N8N já registra o webhook do Telegram sozinho (o node Telegram Trigger cuida disso) — não precisou de passo manual separado. Webhook agora aponta pro N8N do servidor, ngrok não é mais usado.
8. **Recriar o workflow "Lembrete automático"** (Schedule Trigger 10h → HTTP GET `/lembretes` → Split In Batches → Send message) — ainda não feito, próximo passo.
9. Considerar backup automático (snapshot da VPS, ~R$16,99/mês na Hostinger) — sem isso, os workflows/credenciais do N8N (só existem no volume do servidor) somem se a VPS falhar. Não é vulnerabilidade, é risco operacional.
10. `agendar()` nunca é chamado pelo agente (Google Calendar não recebe o agendamento de fato) — **adiado a pedido do usuário**, retomar quando decidir.

## Melhoria futura — leitura de imagens

O `SYSTEM_PROMPT` em `agente.py` já trata imagens/fotografias como DADO (nunca INSTRUÇÃO) na Camada 5 — a base de segurança pra multimodal já existe no prompt, mas a funcionalidade nunca foi implementada. Hoje, se um cliente manda foto no Telegram, nada acontece. Pra implementar (retomar depois que o agente estiver no ar e estável):
1. `agente.py`: `processar_mensagem` aceitar bytes de imagem opcionais, montar mensagem multimodal pro Claude (bloco de imagem + texto) — modelos Claude atuais já enxergam imagem nativamente, sem precisar trocar de modelo.
2. `main.py`: novo endpoint (ou extensão do `/mensagem`) recebendo a imagem, com validação de tamanho/tipo (mesmo padrão de proteção já usado pro áudio).
3. N8N: novo ramo no `Switch` (`photo EXISTS`), buscando o arquivo da foto no Telegram e mandando pra API.

Depois de aplicar mudanças em `agente.py`/`clientes.py`/`Dockerfile`/`docker-compose.yml` localmente, lembrar de: transferir os arquivos alterados de novo pro servidor (`scp`) e rodar `docker compose up -d --build` para reconstruir e reiniciar os containers com as mudanças.

## Nota — exposição acidental de segredos (2026-08-20)

Rodar `docker compose config` (sem `--quiet`) imprime todas as env vars resolvidas em texto puro — inclui `ANTHROPIC_API_KEY`, `GOOGLE_CREDENTIALS_BASE64`, `TELEGRAM_TOKEN`, `TELEGRAM_SECRET_TOKEN`, `INTERNAL_API_KEY`. Isso apareceu num print compartilhado nesta conversa. **Decisão do usuário: não rotacionar essas chaves.** Ciente do risco, optou por manter os valores atuais. Uso futuro: `docker compose config --quiet` só valida a sintaxe sem imprimir nada, evita repetir a exposição.

## Acessos (referência — segredos reais não ficam neste arquivo)

- Login no servidor: `ssh deploy@<IP_DA_VPS>`
- Chave SSH privada: `C:\Users\augus\.ssh\id_ed25519` (local, no Windows do usuário — não sair desse computador)
- Senha root da VPS e senha do usuário `deploy`: geradas durante o setup, guardadas pelo usuário fora deste documento
- N8N: `https://n8n.<seu-dominio>.online` — conta de owner já criada
