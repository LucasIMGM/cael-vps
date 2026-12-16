"""Uma conexão do app do PC.

O que chega do app:
  {"tipo": "ola", "programas": [...]}         ao conectar
  {"tipo": "fala_inicio"}  + áudio (bytes)    quando o detector do app percebe voz
  {"tipo": "fala_fim"}                        quando você ficou em silêncio
  {"tipo": "terminou_de_falar", "resposta": n}  o app terminou de tocar a resposta n
  {"tipo": "resultado", "id": ..., "texto": ...}  resultado de uma ação no PC
  {"tipo": "falar", "texto": ...}             um lembrete que venceu no PC
  {"tipo": "texto", "texto": ...}             pedido digitado (para testar)

O que vai para o app:
  {"tipo": "estado", "valor": ocioso|ouvindo|pensando|falando|conversa}   (cor/movimento da onda)
  bytes = [4 bytes: taxa][áudio int16]                                     (voz do Cael)
  {"tipo": "fim_da_fala", "resposta": n}
  {"tipo": "parar"}                                                         (você interrompeu)
  {"tipo": "acao", "id": ..., "ferramenta": ..., "argumentos": {...}}       (fazer algo no PC)
  {"tipo": "texto", "quem": "voce"|"cael", "texto": ...}                    (para mostrar na janela)
"""

import asyncio
import json
import struct
import threading
import time
import uuid

import numpy as np

from .ouvido import palavras_de, parece_eco

AVISO_INTERRUPCAO = "(Interrompi sua resposta para continuar ou corrigir o que eu estava dizendo.) "
TAXA = 16000


def mensagem_de_erro(erro: Exception) -> str:
    texto = str(erro).lower()
    if "api key" in texto or "401" in texto or "authentication" in texto:
        return "A chave da OpenAI do servidor não funcionou. Confira a variável OPENAI_API_KEY do stack."
    if "rate" in texto or "429" in texto or "quota" in texto:
        return "A OpenAI recusou por limite de uso ou falta de crédito."
    return "Tive um problema para responder agora. Pode tentar de novo?"


class Segmento:
    """Um trecho de fala (do fala_inicio ao fala_fim)."""

    def __init__(self, modo: str):
        self.modo = modo              # "nome" (precisa ter o nome), "comando" (não precisa), "interrupcao"
        self.partes: list[bytes] = []
        self.bytes = 0
        self.ao_vivo = None           # transcrição ao vivo, quando já se sabe que é com você
        self.com_nome = modo == "comando"
        self.checagem: asyncio.Task | None = None
        self.inicio = time.perf_counter()

    @property
    def duracao(self) -> float:
        return self.bytes / 2 / TAXA

    def audio(self) -> bytes:
        return b"".join(self.partes)


class Sessao:
    def __init__(self, nucleo, ws):
        self.n = nucleo
        self.ws = ws
        self.cfg = nucleo.cfg
        e = self.cfg.get("escuta", {})
        self.checar_nome_apos = float(e.get("checar_nome_apos", 1.6))
        self.esperar_pedido = float(e.get("esperar_pedido", 6))
        self.janela_conversa = float(e.get("janela_conversa", 7))
        self.maximo_fala = float(e.get("maximo_fala", 60))
        self.loop = asyncio.get_running_loop()
        self._envio = asyncio.Lock()
        self.estado = "ocioso"
        self.seg: Segmento | None = None
        self.cancelar = threading.Event()
        self.resposta_n = 0
        self.palavras_da_fala: set[str] = set()
        self._timer: asyncio.Task | None = None
        self._acoes: dict[str, asyncio.Future] = {}
        self._tarefas: set[asyncio.Task] = set()
        self._fim_da_fala_em = 0.0

    # ------------------------------------------------------------------ envio
    async def enviar_json(self, dados: dict):
        async with self._envio:
            await self.ws.send_text(json.dumps(dados, ensure_ascii=False))

    async def enviar_audio(self, audio: np.ndarray, taxa: int):
        async with self._envio:
            await self.ws.send_bytes(struct.pack("<I", taxa) + audio.astype(np.int16).tobytes())

    async def _ui(self, valor: str):
        if valor == getattr(self, "_ui_atual", None):
            return                                    # não repete o mesmo estado
        self._ui_atual = valor
        await self.enviar_json({"tipo": "estado", "valor": valor})

    def _tarefa(self, coro):
        t = asyncio.create_task(coro)
        self._tarefas.add(t)
        t.add_done_callback(self._tarefas.discard)
        return t

    # ------------------------------------------------------------------ laço principal
    async def rodar(self):
        self.n.conectou(self)
        await self._ui("ocioso")
        try:
            while True:
                msg = await self.ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    await self._audio(msg["bytes"])
                elif msg.get("text") is not None:
                    await self._mensagem(json.loads(msg["text"]))
        finally:
            self.cancelar.set()
            self.n.desconectou(self)
            for t in list(self._tarefas):
                t.cancel()
            if self.seg and self.seg.ao_vivo:
                await self.seg.ao_vivo.fechar()

    async def _mensagem(self, m: dict):
        tipo = m.get("tipo")
        if tipo == "ola":
            self.n.ferramentas.programas = [str(p) for p in m.get("programas", [])][:50]
            print(f"(app conectado: {m.get('nome_pc', '?')}, {len(self.n.ferramentas.programas)} programas)", flush=True)
        elif tipo == "fala_inicio":
            await self._inicio_fala()
        elif tipo == "fala_fim":
            await self._fim_fala()
        elif tipo == "terminou_de_falar":
            if self.estado == "falando" and m.get("resposta") == self.resposta_n:
                await self._apos_falar()
        elif tipo == "resultado":
            futuro = self._acoes.pop(str(m.get("id")), None)
            if futuro and not futuro.done():
                futuro.set_result(str(m.get("texto", "")))
        elif tipo == "falar":
            self._tarefa(self._falar_texto(str(m.get("texto", "")), aviso=True))
        elif tipo == "texto":
            await self._pedido(str(m.get("texto", "")), precisa_nome=False, interrompeu=False)

    # ------------------------------------------------------------------ fala que chega do app
    async def _inicio_fala(self):
        if self.seg is not None:                      # fim perdido: fecha o anterior
            await self._fim_fala()
        if self.estado in ("esperando_pedido", "conversa"):
            modo = "comando"
        elif self.estado in ("pensando", "falando"):
            modo = "interrupcao"
        else:
            modo = "nome"
        seg = Segmento(modo)
        self.seg = seg
        if modo == "comando":
            self._parar_timer()
            self._estado_antes = self.estado
            self.estado = "gravando"
            self._abrir_ao_vivo(seg)
            await self._ui("ouvindo")

    def _abrir_ao_vivo(self, seg: Segmento):
        ao_vivo = self.n.transcritor.ao_vivo()
        if ao_vivo is None:
            return
        try:
            ao_vivo.comecar()
        except Exception as erro:
            print(f"   (transcrição ao vivo não abriu: {erro})", flush=True)
            return
        for parte in seg.partes:                       # o que já foi dito vai primeiro, na ordem
            ao_vivo._pendente.append(parte)
        seg.ao_vivo = ao_vivo

    async def _audio(self, dados: bytes):
        seg = self.seg
        if seg is None:
            return
        seg.partes.append(dados)
        seg.bytes += len(dados)
        if seg.ao_vivo is not None:
            try:
                await seg.ao_vivo.enviar(dados)
            except Exception as erro:
                print(f"   (transcrição ao vivo caiu: {erro}; vai pelo arquivo)", flush=True)
                await seg.ao_vivo.fechar()
                seg.ao_vivo = None
        elif not seg.com_nome and seg.checagem is None and seg.duracao >= self.checar_nome_apos:
            seg.checagem = self._tarefa(self._checar_nome(seg, cedo=True))
        if seg.duracao >= self.maximo_fala:
            await self._fim_fala()

    async def _checar_nome(self, seg: Segmento, cedo: bool) -> bool:
        audio = np.frombuffer(seg.audio(), dtype=np.int16)
        inicio = time.perf_counter()
        chamou, texto = await self.loop.run_in_executor(self.n.exec_whisper, self.n.ouvido.ouviu_nome, audio)
        if chamou and seg.modo == "interrupcao" and parece_eco(texto, self.palavras_da_fala, self.n.ouvido.nome):
            chamou = False
        print(f"(nome{' cedo' if cedo else ''}: \"{texto}\" -> {'CHAMOU' if chamou else 'não'}, "
              f"{time.perf_counter() - inicio:.1f}s)", flush=True)
        if not chamou or seg.com_nome:
            return chamou
        seg.com_nome = True
        if seg.modo == "interrupcao":
            await self._interromper()
        if self.seg is seg:                           # ainda falando: o resto já vai ao vivo
            self._abrir_ao_vivo(seg)
            self.estado = "gravando"
            self._estado_antes = "ocioso"
            await self._ui("ouvindo")
        return True

    async def _interromper(self):
        self.cancelar.set()
        await self.enviar_json({"tipo": "parar"})
        print("(você interrompeu)", flush=True)

    async def _fim_fala(self):
        seg, self.seg = self.seg, None
        if seg is None:
            return
        self._fim_da_fala_em = time.perf_counter()
        if seg.checagem is not None:
            try:
                await seg.checagem
            except Exception:
                pass
        if not seg.com_nome:
            if seg.duracao < 0.4 or not await self._checar_nome(seg, cedo=False):
                if seg.ao_vivo:
                    await seg.ao_vivo.fechar()
                return                                # não era com ele
        texto = await self._transcrever(seg)
        await self._pedido(texto, precisa_nome=seg.modo != "comando", interrompeu=seg.modo == "interrupcao")

    async def _transcrever(self, seg: Segmento) -> str:
        await self._ui("pensando")
        inicio = time.perf_counter()
        texto, como = "", "ao vivo"
        if seg.ao_vivo is not None:
            try:
                texto = await seg.ao_vivo.concluir()
            except Exception as erro:
                print(f"   (transcrição ao vivo falhou: {str(erro)[:150]})", flush=True)
            finally:
                await seg.ao_vivo.fechar()
        if not texto:
            como = "arquivo"
            texto = await self.loop.run_in_executor(self.n.exec_geral, self.n.transcritor.arquivo, seg.audio())
        print(f"(transcrição {como}: {time.perf_counter() - inicio:.1f}s) \"{texto}\"", flush=True)
        return texto

    # ------------------------------------------------------------------ pedido e resposta
    async def _pedido(self, texto: str, precisa_nome: bool, interrompeu: bool):
        texto = (texto or "").strip()
        if not texto:
            await self._voltar()
            return
        await self.enviar_json({"tipo": "texto", "quem": "voce", "texto": texto})
        if precisa_nome and not self.n.ouvido.nome.tem_pedido(texto):
            # Só chamou ("Cael."): fica verde esperando o pedido.
            self.estado = "esperando_pedido"
            await self._ui("ouvindo")
            self._iniciar_timer(self.esperar_pedido)
            return
        self._tarefa(self._responder((AVISO_INTERRUPCAO if interrompeu else "") + texto))

    async def _responder(self, texto: str):
        self.cancelar = threading.Event()
        cancelar = self.cancelar
        self.n.ferramentas.pediu_encerrar = False
        self.estado = "pensando"
        await self._ui("pensando")
        fila: asyncio.Queue = asyncio.Queue()
        loop = self.loop

        def ao_ter_frase(frase: str):
            loop.call_soon_threadsafe(fila.put_nowait, frase)

        def pensar():
            try:
                self.n.cerebro.responder(texto, ao_ter_frase, cancelado=cancelar.is_set)
            except Exception as erro:
                print(f"   (erro no cérebro: {erro})", flush=True)
                loop.call_soon_threadsafe(fila.put_nowait, mensagem_de_erro(erro))
            finally:
                loop.call_soon_threadsafe(fila.put_nowait, None)

        loop.run_in_executor(self.n.exec_cerebro, pensar)
        await self._falar_da_fila(fila, cancelar)

    async def _falar_texto(self, texto: str, aviso: bool = False):
        """Fala um texto pronto (ex.: lembrete que venceu), sem passar pelo cérebro."""
        if not texto or self.estado in ("pensando", "falando", "gravando"):
            return
        self.cancelar = threading.Event()
        fila: asyncio.Queue = asyncio.Queue()
        fila.put_nowait(texto)
        fila.put_nowait(None)
        await self._falar_da_fila(fila, self.cancelar)

    async def _falar_da_fila(self, fila: asyncio.Queue, cancelar: threading.Event):
        self.resposta_n += 1
        resposta = self.resposta_n
        self.palavras_da_fala = set()
        falou = False
        while True:
            frase = await fila.get()
            if frase is None:
                break
            if cancelar.is_set():
                continue
            self.palavras_da_fala |= palavras_de(frase)
            await self.enviar_json({"tipo": "texto", "quem": "cael", "texto": frase})
            try:
                audio, taxa = await self.loop.run_in_executor(self.n.exec_voz, self.n.voz.sintetizar, frase)
            except Exception as erro:
                print(f"   (sem voz para esta frase: {erro})", flush=True)
                continue
            if cancelar.is_set():
                continue
            if not falou:
                falou = True
                self.estado = "falando"
                await self._ui("falando")
                if self._fim_da_fala_em:
                    print(f"(começou a responder {time.perf_counter() - self._fim_da_fala_em:.1f}s "
                          "depois que você parou de falar)", flush=True)
                    self._fim_da_fala_em = 0.0
            await self.enviar_audio(audio, taxa)
        if cancelar.is_set():
            return                                    # você interrompeu: o novo pedido assume
        await self.enviar_json({"tipo": "fim_da_fala", "resposta": resposta})
        if not falou:
            await self._apos_falar()
        # Se falou, espera o app avisar que terminou de tocar ("terminou_de_falar").

    async def _apos_falar(self):
        if self.n.ferramentas.pediu_encerrar:
            self.n.ferramentas.pediu_encerrar = False
            await self._ocioso()
            return
        self.estado = "conversa"                      # dá para continuar sem dizer o nome
        await self._ui("conversa")
        self._iniciar_timer(self.janela_conversa)

    async def _voltar(self):
        """Trecho sem texto (ruído): volta para onde estava."""
        antes = getattr(self, "_estado_antes", "ocioso")
        if self.estado == "gravando" and antes in ("conversa", "esperando_pedido"):
            self.estado = antes
            await self._ui("conversa" if antes == "conversa" else "ouvindo")
            self._iniciar_timer(self.janela_conversa if antes == "conversa" else self.esperar_pedido)
        elif self.estado in ("gravando", "pensando"):
            await self._ocioso()

    async def _ocioso(self):
        self._parar_timer()
        self.estado = "ocioso"
        await self._ui("ocioso")

    def _iniciar_timer(self, segundos: float):
        self._parar_timer()

        async def esperar():
            await asyncio.sleep(segundos)
            if self.seg is None and self.estado in ("conversa", "esperando_pedido"):
                await self._ocioso()

        self._timer = self._tarefa(esperar())

    def _parar_timer(self):
        if self._timer and not self._timer.done():
            self._timer.cancel()
        self._timer = None

    # ------------------------------------------------------------------ ações no PC
    def executar_no_pc(self, nome: str, argumentos: dict) -> str:
        """Chamado pela thread do cérebro: pede ao app e espera o resultado."""
        futuro = asyncio.run_coroutine_threadsafe(self._pedir_acao(nome, argumentos), self.loop)
        return futuro.result(timeout=25)

    async def _pedir_acao(self, nome: str, argumentos: dict) -> str:
        id_ = uuid.uuid4().hex[:12]
        futuro = self.loop.create_future()
        self._acoes[id_] = futuro
        await self.enviar_json({"tipo": "acao", "id": id_, "ferramenta": nome, "argumentos": argumentos})
        try:
            return await asyncio.wait_for(futuro, timeout=20)
        except asyncio.TimeoutError:
            self._acoes.pop(id_, None)
            return "O app do PC não respondeu a tempo."
