# Revisão de Segurança e Refinamento — Agente Nolan (Sessão 2026-08-16)

> Continuação de `agente-barbearia-nolan-plano.md` — checklist de segurança do Bloco 1 + achados adicionais durante o code review linha a linha do projeto.

## Status geral

- Itens 1-6 do Bloco 1 (segurança): ✅ corrigidos e verificados nesta sessão.
- 2 críticos novos encontrados durante a revisão completa do código: 1 corrigido no processo, 1 pendente (bloqueio do event loop pela chamada ao Claude).
- `agendar()` nunca chamado pelo agente: adiado a pedido do usuário.
- Docker hardening + deploy always-on: pendente (Bloco 5).

---

## ✅ Corrigido nesta sessão

### 1. `.gitignore` com nome errado + segredo solto no diretório
- Arquivo estava salvo como `gitignore` (sem o ponto) — não protegia nada. O projeto ainda não era repositório git, então nada vazou, mas um `git init` + `git add .` teria commitado `.env` e `app/credentials.json` para sempre no histórico.
- `credentials_b64.txt` (cópia solta da credencial do Google em base64, redundante — o código lê `GOOGLE_CREDENTIALS_BASE64` do `.env`, não desse arquivo) foi removido do disco.
- Ações: `Rename-Item gitignore .gitignore`; `Remove-Item credentials_b64.txt`; `.gitignore` atualizado com `credentials_b64.txt`.

### 2. Bypass silencioso do secret do Telegram (`main.py`)
- `if TELEGRAM_SECRET_TOKEN and telegram_token != TELEGRAM_SECRET_TOKEN` pulava a validação inteira se a env var chegasse vazia em produção — fail-open, sem log, sem aviso.
- Corrigido para fail-closed: a aplicação não sobe sem `TELEGRAM_SECRET_TOKEN` definido (`RuntimeError` no boot) e a checagem do header passou a ser incondicional.

### 3. Comparação de segredos não constant-time
- `x_api_key != INTERNAL_API_KEY` e `telegram_token != TELEGRAM_SECRET_TOKEN` comparavam string por byte, parando no primeiro caractere diferente — vetor de timing attack (CWE-208).
- Trocado por `hmac.compare_digest` nos dois pontos. `INTERNAL_API_KEY` também ganhou checagem de boot (`RuntimeError` se ausente), simetricamente ao `TELEGRAM_SECRET_TOKEN`.

### 4. Rate limit contornável via header controlado pelo cliente
- O limiter usava `x-chat-id` (valor decidido por quem chama a API) como chave — se o `x-api-key` (fixo, viaja no N8N) vazasse, dava pra burlar o limite rotacionando esse header a cada requisição.
- Trocado para `request.client.host` (IP real da conexão TCP, não controlável pelo chamador).
- **Pendência para o Bloco 5:** atrás de nginx, isso só funciona direito com `--proxy-headers --forwarded-allow-ips` no Uvicorn e `X-Forwarded-For` configurado no nginx — senão todo o tráfego aparenta vir do IP do proxy e todo mundo cai no mesmo balde de rate limit.

### 5. Transcrição de áudio travava o event loop inteiro
- `transcrever_audio` (função síncrona, pesada — roda o Whisper na CPU) era chamada direto dentro do endpoint `async def transcrever`, sem `await`. Isso travava a API inteira (inclusive `/mensagem` de outros clientes) durante qualquer transcrição em andamento.
- Corrigido com `await run_in_threadpool(transcrever_audio, audio_bytes)` em `main.py`.
- Nota: resolve o "trava tudo", mas não substitui o Bloco 4 do plano original (worker/fila dedicada) — múltiplos áudios simultâneos ainda disputam a mesma CPU, só que sem congelar o resto da API.

### 6. Corpo de requisição sem limite antes do buffer em memória
- `/transcricao` lia o corpo inteiro (`await request.body()`) antes de checar tamanho; `/mensagem` não limitava o campo `nome`.
- Adicionado middleware em `main.py` rejeitando (413) requisições com `Content-Length` acima de 11MB, e `nome: str = Field(max_length=100)` no schema `Mensagem`.
- **Bug colateral encontrado e corrigido no processo:** uma tentativa de aplicar `Field(max_length=500)` em `texto` ficou incompleta como `texto: str = Field` (sem parênteses/argumentos) — isso tornava `texto` silenciosamente opcional com um default inválido (a própria função `Field` do Pydantic), causando `TypeError` não tratado (500 cru) se alguma requisição chegasse sem esse campo. Revertido para `texto: str` simples, mantendo a validação manual de 500 caracteres com a mensagem amigável original.
- **Ressalva para o Bloco 5:** isso é mitigação de aplicação (contornável com `Content-Length` mentiroso ou `Transfer-Encoding: chunked`). A defesa real é `client_max_body_size` no nginx, cortando antes de chegar no Python.

### Model ID (`agente.py:617`, `claude-opus-4-8`)
- Suspeita de ID inválido/desatualizado, levantada durante a revisão. Confirmado pelo usuário: já foi trocado recentemente e funciona em produção local. Sem ação necessária.

---

## 🔴 Pendente — mais urgente agora

### Chamada síncrona ao Claude trava o event loop (mesmo bug do item 5, só que no fluxo mais usado)
- `agente.py:30` instancia `anthropic.Anthropic` (cliente **síncrono**) e `agente.py:616-622` chama `client.messages.create(...)` sem `await`, dentro de `async def processar_mensagem`.
- Efeito: toda mensagem de **texto** — o fluxo mais frequente do bot, não só áudio — bloqueia o event loop inteiro pelo tempo do round-trip ao Claude (até 30s, o timeout configurado). Na prática, hoje a API processa uma conversa de texto por vez, sequencialmente, mesmo com vários clientes escrevendo "ao mesmo tempo".
- Correção proposta (ainda não aplicada):
  ```python
  # agente.py:30
  client = anthropic.AsyncAnthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
  ```
  ```python
  # agente.py:616-622
  resposta = await client.messages.create(
      model="claude-opus-4-8",
      max_tokens=1024,
      timeout=30.0,
      system=SYSTEM_PROMPT + f"\n\nNome do cliente: {nome}",
      messages=messages
  )
  ```
- Compatível com `anthropic==0.25.0`, já presente no `requirements.txt` — sem mudança de dependência.

### `clientes.json` — race condition + escrita não-atômica
- Hoje, o bug acima faz a API rodar de fato serializada — por acidente, isso mascara a race condition, porque nunca duas execuções de `salvar_historico()` (leitura → modificação → escrita do arquivo inteiro) rodam concorrentemente de verdade.
- Ao corrigir o bug do Claude, mensagens passam a ser processadas em paralelo de verdade — e aí a race condition do `clientes.json` passa a ser real e exploitável (duas mensagens do mesmo `chat_id` chegando perto uma da outra podem se sobrescrever).
- **Os dois fixes devem entrar juntos**, não faz sentido resolver um sem o outro antes de produção.
- Mitigação planejada (ainda não detalhada/aplicada): lock de arquivo (biblioteca `filelock`, cross-platform Windows/Linux) em torno do read-modify-write; escrita atômica via arquivo temporário + `os.replace()`; adicionar `encoding="utf-8"` explícito nos `open()` do `clientes.py` (hoje ausente — pode causar `UnicodeDecodeError` em texto acentuado ao rodar localmente no Windows, mesmo funcionando sem problema no container Linux).

---

## 🟡 Adiado a pedido do usuário

### `agendar()` nunca é chamado pelo agente
- `agenda.py` define `agendar()`, mas `agente.py` só importa `buscar_slots_livres` — nunca importa nem chama `agendar`.
- O Nolan conduz toda a conversa de agendamento (nome → serviço → profissional → data → horário → "resumo final, confirma?") e no final **nada é gravado no Google Calendar**. Todo agendamento "confirmado" existe só na resposta de texto da conversa.
- Não é uma vulnerabilidade de segurança — é um bug funcional que quebra a promessa central do produto (agendar de verdade). Precisa virar tool use (function calling) do Claude pra ser corrigido de forma correta.
- Decisão do usuário nesta sessão: tratar depois. Mantido na lista, não bloqueia o restante do trabalho.

---

## ⚪ Ainda não abordado nesta sessão

- **Docker hardening**: container roda como root, sem `mem_limit`/`cpus` no `docker-compose.yml`, sem healthcheck.
- **Deploy always-on (Bloco 5 do plano original)**: VPS + nginx (reverse proxy, SSL, `client_max_body_size`) + revisitar `--proxy-headers`/`X-Forwarded-For` para o rate limit por IP funcionar corretamente atrás do proxy.

---

## Ordem sugerida daqui pra frente

1. Fix do cliente async do Claude (`agente.py`) + fix do `clientes.json` (lock + escrita atômica) — pacote único, concorrência real.
2. Docker hardening.
3. Deploy (Bloco 5): VPS, nginx, SSL, revisão do proxy/rate-limit.
4. `agendar()` via tool use — quando o usuário decidir retomar.
5. Blocos 2-4 do plano original (Postgres, Redis, worker de Whisper) — escala além do "always on" inicial.
