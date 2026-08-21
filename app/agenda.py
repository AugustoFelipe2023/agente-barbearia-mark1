# =============================================================================
# agenda.py — Integração com Google Calendar
# Responsabilidade: consultar slots livres, criar agendamentos e buscar
# compromissos do dia seguinte para envio de lembretes automáticos.
#
# Dependências:
#   - google-api-python-client → client da API do Google Calendar
#   - google-auth → autenticação via Service Account
#   - credentials.json → arquivo de credenciais da Service Account (não versionar)
#   - GOOGLE_CALENDAR_ID → variável de ambiente com o ID do calendário
#
# Possíveis pontos de falha:
#   - credentials.json ausente ou corrompido → get_service() lança FileNotFoundError
#   - GOOGLE_CALENDAR_ID ausente no .env → todas as funções falham silenciosamente
#   - Token da Service Account expirado → google.auth.exceptions.TransportError
#   - Google Calendar API fora do ar → HttpError nas chamadas .execute()
#   - Service Account sem permissão no calendário → HttpError 403
#
# Melhoria futura:
#   - Adicionar cache Redis de 5 minutos nos slots para evitar chamadas
#     repetidas à API do Google a cada mensagem de agendamento
#   - Separar calendários por profissional (Rafael, Bruno, Diego)
#   - Adicionar suporte a cancelamento de eventos
# =============================================================================

from googleapiclient.discovery import build
from google.oauth2 import service_account
from datetime import datetime, timedelta
import os

# -----------------------------------------------------------------------------
# CONFIGURAÇÕES GLOBAIS
#
# SCOPES → permissão de leitura e escrita no Google Calendar
# Usar "calendar.readonly" se quiser apenas leitura (mais seguro em produção)
#
# CALENDAR_ID → ID do calendário alvo, lido do .env
# ATENÇÃO: se None, todas as chamadas à API vão falhar com erro 404
# Verificar sempre se a variável está definida antes de subir o container
#
# CREDENTIALS_FILE → caminho do JSON da Service Account dentro do container
# Mapeado via volume no docker-compose.yml:
#   ./app/credentials.json:/app/credentials.json
# -----------------------------------------------------------------------------
SCOPES = ["https://www.googleapis.com/auth/calendar"]
CALENDAR_ID = os.environ.get("GOOGLE_CALENDAR_ID")


def get_service():
    # ---------------------------------------------------------------------
    # Carrega credenciais da variável de ambiente GOOGLE_CREDENTIALS_BASE64
    # em vez do arquivo credentials.json, evitando exposição no container.
    #
    # Fluxo:
    #   1. Lê a string base64 do .env
    #   2. Decodifica para bytes
    #   3. Converte para dict JSON
    #   4. Cria as credenciais a partir do dict
    #
    # Possíveis erros:
    #   - GOOGLE_CREDENTIALS_BASE64 ausente no .env → ValueError
    #   - Base64 inválido → binascii.Error
    #   - JSON malformado → json.JSONDecodeError
    # ---------------------------------------------------------------------
    import base64
    import json as json_lib

    creds_b64 = os.environ.get("GOOGLE_CREDENTIALS_BASE64")
    if not creds_b64:
        raise ValueError("GOOGLE_CREDENTIALS_BASE64 não encontrada no .env")

    creds_json = json_lib.loads(base64.b64decode(creds_b64).decode("utf-8"))

    creds = service_account.Credentials.from_service_account_info(
        creds_json, scopes=SCOPES
    )
    return build("calendar", "v3", credentials=creds)


# =============================================================================
# FUNÇÃO: buscar_slots_livres
#
# Consulta o Google Calendar e retorna os próximos 6 horários disponíveis
# dentro dos próximos 7 dias, respeitando o horário de funcionamento.
#
# Lógica:
#   1. Busca todos os eventos dos próximos 7 dias
#   2. Extrai os horários de início dos eventos (ocupados)
#   3. Gera slots de hora em hora das 9h às 18h, segunda a sábado
#   4. Filtra os slots que não estão ocupados e são futuros
#   5. Retorna os primeiros 6 slots livres encontrados
#
# Retorna:
#   Lista de strings no formato "DD/MM HH:MM" (ex: ["23/05 09:00", ...])
#   Lista vazia se não houver slots disponíveis
#
# Possíveis erros:
#   - HttpError 403 → Service Account sem permissão no calendário
#   - HttpError 404 → CALENDAR_ID inválido ou calendário inexistente
#   - HttpError 429 → limite de requisições da API do Google atingido
#
# ATENÇÃO: a comparação de slots usa string no formato "%Y-%m-%dT%H:%M"
# Se o evento no Google Calendar tiver timezone diferente de UTC, pode
# causar falsos positivos (slot aparece livre mas está ocupado).
# Melhoria futura: normalizar todos os horários para UTC antes de comparar.
# =============================================================================
def buscar_slots_livres():
    service = get_service()

    # Define janela de busca: agora até 7 dias à frente
    agora = datetime.utcnow()
    fim = agora + timedelta(days=7)

    # Busca todos os eventos na janela definida
    # singleEvents=True expande eventos recorrentes em ocorrências individuais
    # orderBy="startTime" garante ordem cronológica
    eventos = service.events().list(
        calendarId=CALENDAR_ID,
        timeMin=agora.isoformat() + "Z",  # "Z" indica UTC
        timeMax=fim.isoformat() + "Z",
        singleEvents=True,
        orderBy="startTime"
    ).execute()

    # Extrai os horários de início dos eventos ocupados
    # Trunca em 16 caracteres para pegar só "YYYY-MM-DDTHH:MM" sem segundos
    # Possível erro: evento sem "dateTime" (evento de dia inteiro) retorna ""
    # Melhoria futura: filtrar eventos de dia inteiro separadamente
    ocupados = []
    for e in eventos.get("items", []):
        inicio = e["start"].get("dateTime", "")
        ocupados.append(inicio[:16])

    # Gera slots disponíveis hora a hora dentro do horário de funcionamento
    # Começa do dia atual às 9h e avança dia a dia
    slots_livres = []
    dia = agora.replace(hour=9, minute=0, second=0, microsecond=0)

    for _ in range(7):
        # weekday() retorna 0=segunda ... 6=domingo
        # < 6 significa segunda a sábado (domingo excluído)
        if dia.weekday() < 6:
            for hora in range(9, 19):  # 9h até 18h (19 exclusive)
                slot = dia.replace(hour=hora)
                slot_str = slot.strftime("%Y-%m-%dT%H:%M")

                # Slot válido se: não está ocupado E é no futuro
                if slot_str not in ocupados and slot > agora:
                    slots_livres.append(slot.strftime("%d/%m %H:%M"))

                    # Para após encontrar 6 slots — evita lista muito longa
                    if len(slots_livres) >= 6:
                        break

        dia += timedelta(days=1)

        # Saída antecipada do loop externo quando já tem 6 slots
        if len(slots_livres) >= 6:
            break

    return slots_livres


# =============================================================================
# FUNÇÃO: agendar
#
# Cria um novo evento no Google Calendar com os dados do agendamento.
# O chat_id é salvo na descrição do evento para uso no lembrete automático.
#
# Parâmetros:
#   nome      → nome do cliente (usado no título do evento)
#   data_hora → string no formato "DD/MM/YYYY HH:MM"
#   servico   → nome do serviço escolhido (ex: "Combo Corte + Barba")
#   chat_id   → ID do chat no Telegram (salvo na descrição para lembretes)
#
# Retorna:
#   True se o evento foi criado com sucesso
#
# Possíveis erros:
#   - ValueError → data_hora em formato incorreto (strptime falha)
#   - HttpError 403 → Service Account sem permissão de escrita no calendário
#   - HttpError 409 → conflito de horário (Google não bloqueia automaticamente)
#
# ATENÇÃO: o Google Calendar NÃO impede double booking automaticamente.
# Esta função cria o evento mesmo que o horário já esteja ocupado.
# Melhoria futura: verificar disponibilidade antes de criar o evento,
# chamando buscar_slots_livres() e validando o horário escolhido.
#
# Melhoria futura: adicionar o nome do profissional no título do evento
# para facilitar identificação na agenda (ex: "Augusto — Corte | Rafael")
# =============================================================================
def agendar(nome: str, data_hora: str, servico: str, chat_id: str):
    service = get_service()

    # Converte string de data para objeto datetime
    # ATENÇÃO: formato esperado é "DD/MM/YYYY HH:MM" — qualquer variação falha
    inicio = datetime.strptime(data_hora, "%d/%m/%Y %H:%M")
    fim = inicio + timedelta(hours=1)  # Duração fixa de 1h — melhoria: usar duração do serviço

    # Monta o objeto do evento no formato da API do Google Calendar
    # O chat_id na descrição é essencial para o lembrete automático funcionar
    evento = {
        "summary": f"{nome} — {servico}",
        "description": f"chat_id: {chat_id}",
        "start": {"dateTime": inicio.isoformat(), "timeZone": "America/Sao_Paulo"},
        "end": {"dateTime": fim.isoformat(), "timeZone": "America/Sao_Paulo"},
    }

    service.events().insert(calendarId=CALENDAR_ID, body=evento).execute()
    return True


# =============================================================================
# FUNÇÃO: buscar_agendamentos_amanha
#
# Busca todos os eventos do dia seguinte no Google Calendar e retorna
# uma lista formatada de lembretes para envio via Telegram pelo N8N.
#
# Chamada pelo endpoint GET /lembretes da FastAPI, que por sua vez é
# disparado pelo cron job do N8N todo dia às 10h.
#
# Retorna:
#   Lista de dicts no formato:
#   [{"chat_id": "123456", "mensagem": "✂️ Lembrando que..."}, ...]
#   Lista vazia se não houver eventos amanhã
#
# Lógica de extração do chat_id:
#   O chat_id é salvo na descrição do evento pela função agendar().
#   Esta função lê linha por linha a descrição e extrai o valor após "chat_id:"
#   Eventos sem chat_id na descrição (agendados manualmente) são ignorados.
#
# Possíveis erros:
#   - HttpError → falha na chamada ao Google Calendar (rede, permissão, etc.)
#   - ValueError em fromisoformat → formato de data inesperado no evento
#   - IndexError no split(":")[1] → descrição com formato inesperado
#
# Melhoria futura: usar regex para extrair o chat_id da descrição de forma
# mais robusta, evitando falha se a descrição tiver outros ":" no texto
# =============================================================================
def buscar_agendamentos_amanha():
    service = get_service()

    # Calcula o intervalo do dia seguinte em UTC
    amanha = datetime.utcnow() + timedelta(days=1)
    inicio = amanha.replace(hour=0, minute=0, second=0).isoformat() + "Z"
    fim = amanha.replace(hour=23, minute=59, second=59).isoformat() + "Z"

    # Busca eventos do dia seguinte
    eventos = service.events().list(
        calendarId=CALENDAR_ID,
        timeMin=inicio,
        timeMax=fim,
        singleEvents=True,
        orderBy="startTime"
    ).execute()

    lembretes = []
    for e in eventos.get("items", []):
        desc = e.get("description", "")
        chat_id = ""

        # Extrai o chat_id da descrição linha por linha
        # Formato esperado na descrição: "chat_id: 123456789"
        # Eventos sem essa linha são ignorados (agendados manualmente)
        for linha in desc.split("\n"):
            if "chat_id:" in linha:
                chat_id = linha.split(":")[1].strip()

        # Só adiciona lembrete se encontrou um chat_id válido
        if chat_id:
            # Extrai e formata o horário do evento
            # [:16] pega só "YYYY-MM-DDTHH:MM" sem segundos e timezone
            hora = e["start"].get("dateTime", "")[:16]
            hora_fmt = datetime.fromisoformat(hora).strftime("%d/%m às %H:%M")

            lembretes.append({
                "chat_id": chat_id,
                "mensagem": (
                    f"✂️ Lembrando que você tem um horário amanhã *{hora_fmt}* "
                    f"na barbearia.\n\nQualquer dúvida, estou à disposição."
                )
            })

    return lembretes