import os
import hmac
import logging
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded # type: ignore
from pydantic import BaseModel, Field
from agente import processar_mensagem
from agenda import buscar_agendamentos_amanha
from dotenv import load_dotenv
from transcricao import transcrever_audio
from starlette.concurrency import run_in_threadpool

load_dotenv()

# Logger estruturado
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger(__name__)

# Rate limiter — chave por chat_id vindo no header

def get_chat_id(request: Request):
    return request.headers.get("x-chat-id", request.client.host)

limiter = Limiter(key_func=get_chat_id)
app = FastAPI()
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

MAX_BODY_SIZE = 11 * 1024 * 1024  # ~11MB — folga sobre os 10MB de audio, generoso pro JSON de /mensagem

@app.middleware("http")
async def limitar_tamanho_corpo(request: Request, call_next):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_BODY_SIZE:
                return JSONResponse(status_code=413, content={"detail": "Corpo da requisição excede o limite permitido."})
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Content-Length inválido."})
    return await call_next(request)

INTERNAL_API_KEY = os.environ.get("INTERNAL_API_KEY")
TELEGRAM_SECRET_TOKEN = os.environ.get("TELEGRAM_SECRET_TOKEN")
MAX_MSG_LENGTH = 500

if not TELEGRAM_SECRET_TOKEN:
    raise RuntimeError("TELEGRAM_SECRET_TOKEN não definido — obrigatório para subir a aplicação")

if not INTERNAL_API_KEY:
    raise RuntimeError("INTERNAL_API_KEY não definido — obrigatório para subir a aplicação")

async def verificar_token(x_api_key: str):
    if not hmac.compare_digest(x_api_key, INTERNAL_API_KEY):
        raise HTTPException(status_code=401, detail="Token inválido")

class Mensagem(BaseModel):
    model_config = {"coerce_numbers_to_str": True}
    chat_id: str
    nome: str = Field(max_length=100)
    texto: str

@app.post("/mensagem")
@limiter.limit("10/minute")
async def receber_mensagem(request: Request, msg: Mensagem, x_api_key: str = Header(...)):
    await verificar_token(x_api_key)

    # Valida assinatura do Telegram
    # O Telegram envia o secret_token no header X-Telegram-Bot-Api-Secret-Token
    # Se o token não bater, a requisição é rejeitada com 403
    telegram_token = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not hmac.compare_digest(telegram_token, TELEGRAM_SECRET_TOKEN):
        logger.warning(f"TOKEN TELEGRAM INVALIDO | ip={request.client.host}")
        raise HTTPException(status_code=403, detail="Token Telegram inválido")

    # Validacao de tamanho
    if len(msg.texto) > MAX_MSG_LENGTH:
        logger.warning(f"MSG LONGA | chat_id={msg.chat_id} | tamanho={len(msg.texto)}")
        return {"chat_id": msg.chat_id, "resposta": "Por favor, envie mensagens mais curtas. Máximo 500 caracteres."}

    logger.info(f"MSG RECEBIDA | chat_id={msg.chat_id} | nome={msg.nome} | texto={msg.texto[:50]}")

    try:
        resposta = await processar_mensagem(msg.chat_id, msg.nome, msg.texto)
        logger.info(f"MSG RESPONDIDA | chat_id={msg.chat_id}")
        return {"chat_id": msg.chat_id, "resposta": resposta}
    except Exception as e:
        logger.error(f"ERRO | chat_id={msg.chat_id} | erro={str(e)}")
        return {"chat_id": msg.chat_id, "resposta": "Ocorreu um erro. Tente novamente em instantes."}

@app.get("/lembretes")
async def lembretes(x_api_key: str = Header(...)):
    await verificar_token(x_api_key)
    return buscar_agendamentos_amanha()

@app.post("/transcricao")
@limiter.limit("5/minute")
async def transcrever(request: Request, x_api_key: str = Header(...)):
    # Valida token interno
    await verificar_token(x_api_key)

    # Recebe o arquivo de audio em bytes
    audio_bytes = await request.body()

    # Valida se veio algum conteudo
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Arquivo de audio vazio")

    logger.info(f"Audio recebido | tamanho={len(audio_bytes)} bytes")

    try:
        texto = await run_in_threadpool(transcrever_audio, audio_bytes)

        if not texto:
            return {"texto": "", "aviso": "Nenhuma fala detectada no audio"}

        return {"texto": texto}

    except ValueError as e:
        # Erros de validacao — tamanho, duracao, modelo indisponivel
        raise HTTPException(status_code=400, detail=str(e))

    except Exception as e:
        logger.error(f"Erro inesperado na transcricao | erro={str(e)}")
        raise HTTPException(status_code=500, detail="Erro interno na transcricao")