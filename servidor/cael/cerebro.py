"""O "cérebro": recebe o que você falou (em texto), decide se precisa usar ferramentas
e devolve a resposta que vai ser falada. Usa a Responses API da OpenAI (GPT-6 Luna)."""

import datetime as dt
import json
import re
import threading
import time
from zoneinfo import ZoneInfo

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]

# Endereço entre parênteses, aceitando parênteses dentro dele (ex.: wikipedia.org/wiki/Nome_(mitologia))
_URL_ENTRE_PARENTESES = r"\((?:[^()\s]|\([^()\s]*\))*\)"


def _texto_do_link(m: re.Match) -> str:
    texto = m.group(1).strip()
    # "[pt.wikipedia.org](...)" é só a fonte: some. "[clique aqui](...)" vira "clique aqui".
    return "" if (" " not in texto and "." in texto) else texto


def limpar_para_fala(texto: str) -> str:
    """Tira o que não faz sentido ser lido em voz alta (links, citações, markdown, emojis, raciocínio)."""
    texto = re.sub(r"<think>.*?</think>", "", texto, flags=re.S)
    texto = re.sub(r"\(\s*\[[^\]]*\]" + _URL_ENTRE_PARENTESES + r"\s*\)", "", texto)   # citações da pesquisa
    texto = re.sub(r"\[([^\]]*)\]" + _URL_ENTRE_PARENTESES, _texto_do_link, texto)     # links em markdown
    texto = re.sub(r"https?://\S+", "", texto)
    texto = re.sub(r"\(\s*\)", "", texto)
    texto = re.sub(r"[*_#`>|]", "", texto)
    texto = re.sub(r"^\s*[-•]\s*", "", texto, flags=re.M)
    texto = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", texto)
    texto = re.sub(r"\s+", " ", texto)
    return re.sub(r"\s+([.,;:!?])", r"\1", texto).strip()


class SeparadorDeFrases:
    """Recebe o texto da IA aos pedacinhos e devolve frases completas, prontas para virar voz.
    É isso que faz ele começar a falar antes da IA terminar de escrever a resposta."""

    _FIM_DE_FRASE = re.compile(r"[.!?…](?=\s)|\n")

    def __init__(self, minimo: int = 20):
        self.buffer = ""
        self.minimo = minimo          # frases muito curtas ("Sim.") são juntadas com a seguinte

    def adicionar(self, pedaco: str) -> list[str]:
        self.buffer += pedaco
        if "<think>" in self.buffer and "</think>" not in self.buffer:
            return []
        self.buffer = re.sub(r"<think>.*?</think>", "", self.buffer, flags=re.S)
        frases = []
        while True:
            corte = next((m.end() for m in self._FIM_DE_FRASE.finditer(self.buffer) if m.end() >= self.minimo), None)
            if corte is None:
                return frases
            frase, self.buffer = limpar_para_fala(self.buffer[:corte]), self.buffer[corte:]
            if frase:
                frases.append(frase)

    def terminar(self) -> list[str]:
        frase, self.buffer = limpar_para_fala(self.buffer), ""
        return [frase] if frase else []


class Cerebro:
    """Memória em "turnos" (sua fala + tudo até a resposta final, ferramentas incluídas)."""

    def __init__(self, cfg: dict, ferramentas, cliente=None):
        self.cfg = cfg
        self.ferramentas = ferramentas
        c, g = cfg["cerebro"], cfg["geral"]
        self.max_turnos = int(c.get("max_turnos_memoria", 12))
        self.esquecer_apos = float(c.get("esquecer_apos_minutos", 15)) * 60
        self.fuso = ZoneInfo(g.get("fuso", "America/Recife"))
        self.turnos: list[list] = []
        self.ultimo_uso = time.monotonic()
        self._trava = threading.Lock()   # uma resposta por vez (a memória é uma só)
        if cliente is None:
            import openai
            cliente = openai.OpenAI(api_key=cfg["segredos"]["openai"] or None)
        self.cliente = cliente
        self.modelo = c.get("modelo_openai", "gpt-6-luna")
        self.raciocinio = c.get("raciocinio_openai", "none")
        self.pesquisa_web = bool(c.get("pesquisa_web", True))

    def tools(self) -> list[dict]:
        # Montadas a cada resposta: a lista de programas do PC chega quando o app conecta.
        tools = self.ferramentas.esquemas_openai()
        if self.pesquisa_web:
            g = self.cfg["geral"]
            tools.append({"type": "web_search",
                          "user_location": {"type": "approximate", "city": g.get("cidade", ""),
                                            "country": "BR", "timezone": g.get("fuso", "America/Recife")}})
        return tools

    def sistema(self) -> str:
        g = self.cfg["geral"]
        agora = dt.datetime.now(self.fuso)
        contexto = ("\n\n# Contexto atual\n"
                    f"- Agora: {DIAS[agora.weekday()]}, {agora:%d/%m/%Y}, {agora:%H:%M}\n"
                    f"- Usuário: {g.get('nome_usuario', '')}\n"
                    f"- Cidade: {g.get('cidade', '')}\n")
        return self.cfg["personalidade"].replace("{nome}", g.get("nome_assistente", "Cael")) + contexto

    def responder(self, texto: str, ao_ter_frase=None, cancelado=lambda: False) -> str:
        """Responde ao texto. Com `ao_ter_frase`, cada frase é entregue assim que fica pronta.
        `cancelado()` verdadeiro = você interrompeu: as frases seguintes deixam de ser entregues."""
        with self._trava:
            if time.monotonic() - self.ultimo_uso > self.esquecer_apos:
                self.turnos.clear()
            self.ultimo_uso = time.monotonic()
            turno = [{"role": "user", "content": texto}]
            separador, entregues = SeparadorDeFrases(), [0]

            def entregar(frase: str):
                if ao_ter_frase and not cancelado():
                    entregues[0] += 1
                    ao_ter_frase(frase)

            def ao_ter_texto(pedaco: str):
                for frase in separador.adicionar(pedaco):
                    entregar(frase)

            resposta = self._pensar(turno, ao_ter_texto)
            for frase in separador.terminar():
                entregar(frase)
            if entregues[0] == 0 and not cancelado():
                entregar("Feito.")             # só usou ferramenta, sem texto: confirma assim mesmo
            self.turnos.append(turno)
            self.turnos = self.turnos[-self.max_turnos:]
            return limpar_para_fala(resposta) or "Feito."

    def _pensar(self, turno: list, ao_ter_texto) -> str:
        for _ in range(8):   # limite de idas e voltas, para não ficar em loop
            pedido = dict(model=self.modelo, instructions=self.sistema(),
                          input=[m for t in self.turnos for m in t] + turno, tools=self.tools(),
                          reasoning={"effort": self.raciocinio}, max_output_tokens=2000, max_tool_calls=3)
            r = None
            for evento in self.cliente.responses.create(**pedido, stream=True):
                if evento.type == "response.output_text.delta":
                    ao_ter_texto(evento.delta)
                elif evento.type in ("response.completed", "response.incomplete"):
                    r = evento.response
                elif evento.type in ("response.failed", "error"):
                    raise RuntimeError(f"a OpenAI devolveu erro: {getattr(evento, 'response', evento)}")
            if r is None:
                raise RuntimeError("a resposta da OpenAI veio incompleta")
            turno.extend(r.output)
            chamadas = [item for item in r.output if item.type == "function_call"]
            if not chamadas:
                return r.output_text
            for chamada in chamadas:
                try:
                    argumentos = json.loads(chamada.arguments or "{}")
                except json.JSONDecodeError:
                    argumentos = {}
                saida = self.ferramentas.executar(chamada.name, argumentos)
                turno.append({"type": "function_call_output", "call_id": chamada.call_id, "output": saida})
        return "Me enrolei aqui com essa. Pode pedir de novo?"
