# =============================================================================
# transcricao.py — Transcricao de audio via Faster Whisper
# Responsabilidade: receber bytes de audio, validar, transcrever e retornar texto.
#
# Modelo: base — boa precisao, leve, roda bem em CPU sem GPU dedicada
#
# Seguranca implementada:
#   - Validacao de tamanho maximo do arquivo (10MB)
#   - Validacao de duracao maxima do audio (5 minutos)
#   - Limpeza garantida do arquivo temporario via finally
#   - Rate limiting aplicado no endpoint (main.py)
#
# Possiveis pontos de falha:
#   - Arquivo de audio corrompido ou formato nao suportado pelo ffmpeg
#   - Memoria insuficiente para carregar o modelo (~500MB RAM para base)
#   - ffmpeg nao instalado no container (instalado no Dockerfile)
#   - Download do modelo falha na primeira execucao (sem internet no container)
#
# Melhoria futura:
#   - Pre-baixar o modelo no Dockerfile para evitar download em producao
#   - Suportar modelos maiores (small, medium) em servidores com mais RAM/GPU
#   - Adicionar deteccao automatica de idioma quando language=None
# =============================================================================

import logging
import tempfile
import os
from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------------
# CONSTANTES DE VALIDACAO
#
# AUDIO_MAX_SIZE → 10MB em bytes — evita uploads de arquivos gigantes
# AUDIO_MAX_DURATION → 300 segundos (5 minutos) — evita audios longos
#   que travem a CPU por muito tempo
#
# Melhoria futura: tornar esses valores configuráveis via variavel de ambiente
# -----------------------------------------------------------------------------
AUDIO_MAX_SIZE = 10 * 1024 * 1024  # 10MB
AUDIO_MAX_DURATION = 300           # 5 minutos em segundos

# -----------------------------------------------------------------------------
# Carrega o modelo Whisper na inicializacao do modulo
#
# device="cpu"        → roda na CPU (sem GPU dedicada na maquina atual)
# compute_type="int8" → quantizacao que reduz uso de memoria na CPU em ~50%
#
# ATENCAO: o modelo e baixado automaticamente na primeira execucao (~150MB)
# Isso pode causar lentidao na primeira requisicao de audio apos o deploy.
#
# Melhoria futura: adicionar no Dockerfile:
#   RUN python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu')"
# Isso pre-baixa o modelo durante o build, evitando download em producao.
#
# Possivel erro: se o container nao tiver acesso a internet na primeira
# execucao, o download falha e todas as requisicoes de audio vao falhar.
# -----------------------------------------------------------------------------
try:
    logger.info("Carregando modelo Whisper base...")
    model = WhisperModel("base", device="cpu", compute_type="int8")
    logger.info("Modelo Whisper carregado com sucesso!")
except Exception as e:
    logger.error(f"ERRO ao carregar modelo Whisper | erro={str(e)}")
    model = None


# =============================================================================
# FUNCAO: transcrever_audio
#
# Valida e transcreve um arquivo de audio para texto em portugues.
#
# Parametros:
#   audio_bytes → conteudo binario do arquivo de audio (ogg, mp3, wav, etc.)
#   language    → idioma do audio (default: "pt" para portugues brasileiro)
#
# Retorna:
#   string com o texto transcrito
#   string vazia se nao conseguir transcrever ou audio sem fala detectada
#
# Possiveis erros tratados:
#   - Modelo nao carregado → retorna erro imediato sem tentar transcrever
#   - Arquivo muito grande → raise ValueError antes de processar
#   - Audio muito longo → raise ValueError apos detectar duracao
#   - Erro no Whisper → capturado no except, retorna string vazia
#   - Erro ao deletar temp → capturado no finally, loga mas nao propaga
# =============================================================================
def transcrever_audio(audio_bytes: bytes, language: str = "pt") -> str:

    # -------------------------------------------------------------------------
    # VALIDACAO 1 — Modelo carregado
    # Se o modelo nao carregou na inicializacao, nao tenta transcrever
    # -------------------------------------------------------------------------
    if model is None:
        logger.error("Modelo Whisper nao disponivel")
        raise ValueError("Servico de transcricao indisponivel. Tente novamente.")

    # -------------------------------------------------------------------------
    # VALIDACAO 2 — Tamanho do arquivo
    # Rejeita arquivos maiores que 10MB antes de salvar no disco
    # Evita consumo desnecessario de disco e memoria
    # -------------------------------------------------------------------------
    if len(audio_bytes) > AUDIO_MAX_SIZE:
        logger.warning(f"Audio muito grande | tamanho={len(audio_bytes)} bytes")
        raise ValueError(f"Arquivo de audio muito grande. Maximo permitido: 10MB.")

    # Salva o audio em arquivo temporario para o Whisper processar
    # O Whisper nao aceita bytes diretamente — precisa de um caminho de arquivo
    # delete=False porque precisamos do caminho apos fechar o arquivo
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name

        logger.info(f"Transcrevendo audio | tamanho={len(audio_bytes)} bytes")

        # ---------------------------------------------------------------------
        # TRANSCRICAO com validacao de duracao
        #
        # beam_size=5 → qualidade de transcricao (maior = melhor mas mais lento)
        # A transcricao retorna um gerador de segmentos e informacoes do audio
        #
        # info.duration contem a duracao total do audio em segundos
        # Verificamos ANTES de iterar os segmentos para rejeitar audios longos
        # sem processar o conteudo inteiro
        # ---------------------------------------------------------------------
        segments, info = model.transcribe(tmp_path, language=language, beam_size=5)

        # -------------------------------------------------------------------------
        # VALIDACAO 3 — Duracao do audio
        # Rejeita audios mais longos que 5 minutos para proteger a CPU
        # -------------------------------------------------------------------------
        if info.duration > AUDIO_MAX_DURATION:
            logger.warning(f"Audio muito longo | duracao={info.duration:.1f}s")
            raise ValueError(f"Audio muito longo. Maximo permitido: 5 minutos.")

        # Junta todos os segmentos transcritos em um unico texto
        texto = " ".join(segment.text.strip() for segment in segments)
        texto = texto.strip()

        logger.info(f"Transcricao concluida | preview={texto[:80]}")
        return texto

    except ValueError:
        # Re-propaga erros de validacao sem logar como erro do sistema
        raise

    except Exception as e:
        logger.error(f"Erro na transcricao | erro={str(e)}")
        return ""

    finally:
        # ---------------------------------------------------------------------
        # LIMPEZA GARANTIDA do arquivo temporario
        # O finally executa mesmo em caso de excecao ou return antecipado
        # Evita acumulo de arquivos de audio no container ao longo do tempo
        # ---------------------------------------------------------------------
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception as e:
                logger.warning(f"Nao foi possivel remover arquivo temp | path={tmp_path} | erro={str(e)}")