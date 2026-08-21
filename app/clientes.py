# =============================================================================
# clientes.py — Gerenciamento de histórico de clientes
# Responsabilidade: ler e escrever o histórico de conversas de cada cliente
# em um arquivo JSON local (clientes.json).
#
# Estrutura do clientes.json:
# {
#   "123456789": {
#     "nome": "Augusto",
#     "historico": [
#       "user|Olá, quero agendar",
#       "assistant|Olá! Sou o Nolan..."
#     ]
#   }
# }
#
# Dependências:
#   - json → leitura e escrita do arquivo
#   - os   → verificação de existência do arquivo
#
# Possíveis pontos de falha:
#   - clientes.json corrompido → json.load() lança JSONDecodeError
#   - clientes.json sem permissão de escrita → open() lança PermissionError
#   - Docker criou pasta no lugar do arquivo → IsADirectoryError
#   - Acesso simultâneo de múltiplos clientes → race condition (sem lock)
#
# Melhoria futura (versão produção):
#   - Substituir clientes.json por Supabase (PostgreSQL gerenciado)
#   - Adicionar TTL de 7 dias no histórico para expirar conversas antigas
#   - Implementar lock de arquivo para evitar race condition em alto volume
#   - Adicionar campo updated_at para rastrear última interação do cliente
# =============================================================================

import json
import os
from filelock import FileLock

# -----------------------------------------------------------------------------
# DB_PATH — Caminho do arquivo de banco de dados local
#
# Em produção via Docker, este arquivo fica dentro do container em /app/
# O Dockerfile garante a criação com: RUN echo "{}" > /app/clientes.json
#
# ATENÇÃO: se o container for recriado sem volume mapeado, o arquivo é
# recriado vazio e todo o histórico de clientes é perdido.
# Melhoria futura: mapear via volume no docker-compose.yml ou migrar
# para Supabase para garantir persistência entre reinicializações.
# -----------------------------------------------------------------------------
DB_PATH = "clientes.json"
LOCK_PATH = DB_PATH + ".lock"
lock = FileLock(LOCK_PATH, timeout=5)  # Timeout de 5 segundos para evitar deadlock



# =============================================================================
# FUNÇÃO: carregar_clientes
#
# Lê o arquivo clientes.json e retorna o dicionário completo de clientes.
# Se o arquivo não existir, retorna um dicionário vazio (primeiro uso).
#
# Retorna:
#   dict com todos os clientes e seus históricos
#   {} se o arquivo não existir ainda
#
# Possíveis erros:
#   - JSONDecodeError → arquivo existe mas está corrompido ou vazio ("{}" é ok,
#     mas "" ou conteúdo inválido quebra o json.load()
#   - PermissionError → arquivo sem permissão de leitura no container
#   - IsADirectoryError → Docker criou uma pasta no lugar do arquivo
#     (acontece quando o volume é montado antes do arquivo existir)
#
# Melhoria futura: adicionar try/except para tratar JSONDecodeError e
# recriar o arquivo vazio automaticamente em caso de corrupção,
# evitando que um arquivo corrompido derrube todo o agente.
# =============================================================================
def carregar_clientes():
    # Verifica se o arquivo existe antes de tentar abrir
    # Evita FileNotFoundError na primeira execução
    if not os.path.exists(DB_PATH):
        return {}

    with open(DB_PATH, "r", encoding="utf-8") as f:
        return json.load(f)



# =============================================================================
# FUNÇÃO: salvar_clientes
#
# Sobrescreve o arquivo clientes.json com o dicionário atualizado.
# Usa ensure_ascii=False para preservar caracteres especiais (ã, ç, é, etc.)
# Usa indent=2 para manter o arquivo legível para debug manual.
#
# Parâmetros:
#   dados → dicionário completo de clientes a ser salvo
#
# Possíveis erros:
#   - PermissionError → arquivo sem permissão de escrita
#   - OSError → disco cheio ou sistema de arquivos com problema
#
# ATENÇÃO: esta função sobrescreve o arquivo inteiro a cada escrita.
# Em alto volume (muitos clientes simultâneos), isso pode causar race condition
# onde uma escrita sobrepõe outra, resultando em perda de dados.
# Melhoria futura: usar filelock ou migrar para banco de dados com transações.
# =============================================================================
def salvar_clientes(dados):
    tmp_path = DB_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, DB_PATH)



# =============================================================================
# FUNÇÃO: buscar_cliente
#
# Busca e retorna os dados de um cliente específico pelo chat_id.
# Converte o chat_id para string para garantir consistência das chaves,
# já que o Telegram envia o chat_id como inteiro mas salvamos como string.
#
# Parâmetros:
#   chat_id → ID do chat no Telegram (aceita int ou str)
#
# Retorna:
#   dict com {"nome": str, "historico": []} se o cliente existir
#   None se o cliente não for encontrado (primeiro contato)
#
# Possíveis erros:
#   - Todos os erros de carregar_clientes() se propagam aqui
#
# Melhoria futura: criar o cliente automaticamente nesta função se não existir,
# centralizando a lógica de criação que hoje está em salvar_historico()
# =============================================================================
def buscar_cliente(chat_id: str):
    with lock:
        clientes = carregar_clientes()
        return clientes.get(str(chat_id))



# =============================================================================
# FUNÇÃO: salvar_historico
#
# Salva uma nova mensagem no histórico do cliente, criando o registro
# do cliente se for o primeiro contato.
#
# Parâmetros:
#   chat_id  → ID do chat no Telegram
#   nome     → primeiro nome do cliente (capturado pelo Telegram)
#   mensagem → string no formato "role|conteúdo"
#              ex: "user|Quero agendar um corte"
#              ex: "assistant|Olá! Sou o Nolan..."
#
# Lógica:
#   1. Carrega todos os clientes do arquivo
#   2. Se o chat_id não existe, cria o registro com histórico vazio
#   3. Adiciona a nova mensagem ao histórico
#   4. Trunca o histórico para os últimos 10 turnos (evita crescimento infinito)
#   5. Salva o arquivo atualizado
#
# Possíveis erros:
#   - Todos os erros de carregar_clientes() e salvar_clientes()
#   - Race condition se dois clientes diferentes salvarem simultaneamente
#     (um pode sobrescrever o registro do outro)
#
# ATENÇÃO: o limite de 10 turnos é aplicado por mensagem individual,
# não por par user/assistant. Ou seja, mantém as últimas 10 mensagens,
# que equivalem a aproximadamente 5 turnos de conversa.
# Melhoria futura: aumentar para 20 ou calcular por pares de turnos.
#
# Melhoria futura: adicionar campo updated_at para implementar TTL de 7 dias
# e limpar histórico de clientes inativos automaticamente:
#   clientes[chave]["updated_at"] = datetime.now().isoformat()
# =============================================================================
def salvar_historico(chat_id: str, nome: str, mensagem: str):
    with lock:
        clientes = carregar_clientes()
        chave = str(chat_id)

        if chave not in clientes:
            clientes[chave] = {"nome": nome, "historico": []}

        clientes[chave]["historico"].append(mensagem)
        clientes[chave]["historico"] = clientes[chave]["historico"][-10:]

        salvar_clientes(clientes)
