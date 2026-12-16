"""As "mãos" do Cael: ações que a IA pode pedir.

- Ações no PC (abrir programa, música, status do PC, lembrete, anotar): o servidor pede e o
  APP no seu computador executa e devolve o resultado. Se o app não estiver conectado, a IA
  recebe um aviso e explica.
- Finanças: o servidor consulta direto o serviço de finanças (mesma VPS).

A IA só escolhe entre opções fechadas (ex.: os programas que o app informou). Ela nunca
recebe um terminal livre.
"""

TECLAS_DE_MIDIA = ["tocar_pausar", "proxima", "anterior", "volume_mais", "volume_menos", "mudo"]
NO_PC = {"abrir_programa", "abrir_site", "pesquisar", "controlar_midia", "status_do_pc", "criar_lembrete", "anotar"}


class Ferramentas:
    def __init__(self, cfg: dict):
        self.financas_url = (cfg.get("financas", {}).get("url") or "").strip().rstrip("/")
        self.financas_token = cfg["segredos"].get("financas_token", "").strip()
        self.programas: list[str] = []     # nomes que o app do PC informa ao conectar
        self.no_pc = None                  # função (nome, argumentos) -> texto, ligada pela sessão
        self.pediu_encerrar = False

    @property
    def financas_ligado(self) -> bool:
        return bool(self.financas_url and self.financas_token)

    # ------------------------------------------------------------------ definições
    def _definicoes(self) -> list[dict]:
        defs = []
        if self.programas:
            defs.append({
                "nome": "abrir_programa",
                "descricao": "Abre um programa no computador do usuário.",
                "parametros": {"type": "object", "properties": {
                    "programa": {"type": "string", "enum": list(self.programas)}}, "required": ["programa"]},
            })
        defs += [
            {"nome": "abrir_site", "descricao": "Abre um endereço da internet no navegador do usuário.",
             "parametros": {"type": "object", "properties": {
                 "url": {"type": "string", "description": "Endereço completo, ex.: https://github.com"}},
                 "required": ["url"]}},
            {"nome": "pesquisar",
             "descricao": "Abre uma pesquisa no navegador para o usuário ver na tela "
                          "(Google, ou YouTube para vídeos e músicas).",
             "parametros": {"type": "object", "properties": {
                 "termo": {"type": "string"}, "onde": {"type": "string", "enum": ["google", "youtube"]}},
                 "required": ["termo", "onde"]}},
            {"nome": "controlar_midia", "descricao": "Controla a música/vídeo que está tocando e o volume do PC.",
             "parametros": {"type": "object", "properties": {
                 "acao": {"type": "string", "enum": TECLAS_DE_MIDIA},
                 "vezes": {"type": "integer", "description": "Quantas vezes repetir (útil para volume). Padrão 1."}},
                 "required": ["acao"]}},
            {"nome": "status_do_pc",
             "descricao": "Informa uso de processador, memória, disco, bateria e há quanto tempo o PC está ligado.",
             "parametros": {"type": "object", "properties": {}}},
            {"nome": "criar_lembrete",
             "descricao": "Cria um lembrete falado daqui a alguns minutos (o app do PC precisa estar aberto).",
             "parametros": {"type": "object", "properties": {
                 "minutos": {"type": "number"},
                 "mensagem": {"type": "string", "description": "O que falar quando der a hora."}},
                 "required": ["minutos", "mensagem"]}},
            {"nome": "anotar", "descricao": "Salva uma anotação do usuário no arquivo de notas do PC.",
             "parametros": {"type": "object", "properties": {"texto": {"type": "string"}}, "required": ["texto"]}},
            *(self._definicoes_financas() if self.financas_ligado else []),
            {"nome": "encerrar_conversa",
             "descricao": "Use quando o usuário se despedir ou disser que não precisa de mais nada. "
                          "Depois da sua resposta, o assistente volta a esperar ser chamado pelo nome.",
             "parametros": {"type": "object", "properties": {}}},
        ]
        return defs

    def _definicoes_financas(self) -> list[dict]:
        periodo = {"type": "string", "enum": ["hoje", "ontem", "semana", "mes", "mes_passado", "30dias"],
                   "description": "semana = de segunda até hoje; mes = do dia 1 até hoje. "
                                  "Não use junto com data."}
        data = {"type": "string", "description": "Para um dia específico ('quinta passada', 'dia 5', 'sábado'): "
                                                 "a data no formato AAAA-MM-DD, calculada a partir da data de hoje "
                                                 "que está nas suas instruções. Com 'ate', vira um intervalo."}
        ate = {"type": "string", "description": "Fim do intervalo (AAAA-MM-DD), só junto com data."}
        perfil = {"type": "string", "enum": ["todos", "pessoal", "mei"],
                  "description": "pessoal = contas de pessoa física (Nubank); mei = conta da empresa/CNPJ "
                                 "(Santander). Use todos se o usuário não especificar."}
        return [
            {
                "nome": "financas_resumo",
                "descricao": "Resumo das finanças do usuário num período: quanto gastou e recebeu, em quê "
                             "e o maior gasto, separando pessoal e MEI. Use para 'quanto gastei', "
                             "'como estão meus gastos', 'relatório do dia/da semana/do mês'.",
                "parametros": {"type": "object", "properties": {"periodo": periodo, "data": data, "ate": ate,
                                                                 "perfil": perfil}},
            },
            {
                "nome": "financas_transacoes",
                "descricao": "Lista as movimentações (gastos e entradas) de um período, com filtros. Use para "
                             "'quanto gastei no iFood', 'quais foram meus gastos com jogos', 'recebi algum Pix'.",
                "parametros": {"type": "object", "properties": {
                    "periodo": periodo, "data": data, "ate": ate, "perfil": perfil,
                    "busca": {"type": "string", "description": "Parte do nome do lugar ou pessoa, ex.: ifood, uber."},
                    "categoria": {"type": "string", "description": "Ex.: Alimentação, Mercado, Transporte, Jogos, "
                                  "Assinaturas, Saúde, Compras, Impostos do MEI, Transferência, Recebimentos."},
                    "tipo": {"type": "string", "enum": ["saida", "entrada"]},
                    "limite": {"type": "integer", "description": "Quantas no máximo. Padrão 10."}}},
            },
            {
                "nome": "financas_saldos",
                "descricao": "Saldo atual das contas do usuário (pessoal e MEI) e fatura dos cartões.",
                "parametros": {"type": "object", "properties": {}},
            },
            {
                "nome": "financas_atualizar",
                "descricao": "Busca agora no Pluggy as movimentações novas que já chegaram do banco. Use só se o "
                             "usuário pedir para atualizar as finanças.",
                "parametros": {"type": "object", "properties": {}},
            },
        ]

    def esquemas_openai(self) -> list[dict]:
        return [{"type": "function", "name": d["nome"], "description": d["descricao"],
                 "parameters": d["parametros"], "strict": False} for d in self._definicoes()]

    # ------------------------------------------------------------------ execução
    def executar(self, nome: str, argumentos: dict | None) -> str:
        argumentos = argumentos or {}
        print(f"   [ferramenta] {nome} {argumentos}", flush=True)
        if nome in NO_PC:
            if self.no_pc is None:
                return "O app do PC não está conectado agora, então não consigo fazer isso no computador."
            try:
                return str(self.no_pc(nome, argumentos))
            except Exception as erro:
                return f"O app do PC não respondeu: {erro}"
        funcao = getattr(self, f"_{nome}", None)
        if funcao is None:
            return f"Erro: a ferramenta {nome} não existe."
        try:
            return str(funcao(**argumentos))
        except Exception as erro:  # o erro volta pra IA, que explica pra você
            return f"Erro ao executar {nome}: {erro}"

    # ------------------------------------------------------------------ finanças (VPS)
    def _financas(self, metodo: str, caminho: str, tempo: float = 15, **parametros):
        import requests
        try:
            r = requests.request(metodo, f"{self.financas_url}{caminho}", timeout=tempo,
                                 headers={"Authorization": f"Bearer {self.financas_token}"},
                                 params={k: v for k, v in parametros.items() if v not in (None, "", "todos")})
        except requests.RequestException:
            raise RuntimeError("não consegui falar com o serviço de finanças. Veja se o stack financas "
                               "está no ar e na mesma rede do Cael") from None
        if r.status_code == 401:
            raise RuntimeError("o serviço de finanças recusou o token (FINANCAS_TOKEN do stack)")
        if r.status_code >= 400:
            raise RuntimeError(f"o serviço de finanças respondeu {r.status_code}: {r.text[:150]}")
        return r.json()

    @staticmethod
    def _reais(valor: float) -> str:
        return "R$ " + f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    @staticmethod
    def _quando(periodo: str | None, data: str | None, ate: str | None) -> dict:
        """Um dia/intervalo (data, ate) tem prioridade sobre o período fixo."""
        if data:
            return {"de": data, "ate": ate or data}
        return {"periodo": periodo or "hoje"}

    def _financas_resumo(self, periodo: str | None = None, perfil: str = "todos", data: str | None = None,
                         ate: str | None = None) -> str:
        d = self._financas("GET", "/resumo", perfil=perfil, **self._quando(periodo, data, ate))
        partes = [d["texto_para_falar"]]
        if d["quantidade"]["saidas"] or d["quantidade"]["entradas"]:
            if d.get("por_perfil") and len(d["por_perfil"]) > 1:
                partes.append("Por perfil: " + "; ".join(
                    f"{k}: saídas {self._reais(v['saidas'])}, entradas {self._reais(v['entradas'])}"
                    for k, v in d["por_perfil"].items()) + ".")
            if d["por_categoria"]:
                partes.append("Gastos por categoria: " + "; ".join(
                    f"{c['categoria']} {self._reais(c['valor'])}" for c in d["por_categoria"][:6]) + ".")
            if d["maiores_gastos"]:
                partes.append("Maiores gastos: " + "; ".join(
                    f"{self._reais(m['valor'])} em {m['onde']} ({m['perfil']}, dia {m['dia'][8:10]})"
                    for m in d["maiores_gastos"][:3]) + ".")
        if d.get("ultimo_dia_com_dados"):
            partes.append(f"(Movimentação mais recente vinda do banco: {d['ultimo_dia_com_dados']}.)")
        return " ".join(partes)

    def _financas_transacoes(self, periodo: str | None = None, perfil: str = "todos", busca: str | None = None,
                             categoria: str | None = None, tipo: str | None = None, limite: int = 10,
                             data: str | None = None, ate: str | None = None) -> str:
        lista = self._financas("GET", "/transacoes", perfil=perfil, busca=busca, categoria=categoria, tipo=tipo,
                               limite=max(1, min(int(limite or 10), 30)), **self._quando(periodo, data, ate))
        if not lista:
            return "Nenhuma movimentação encontrada com esses filtros."
        linhas, total = [], 0.0
        for t in lista:
            if not t["fora_dos_totais"] and t["tipo"] == "saida":
                total += t["valor"]
            linhas.append(f"{t['quando'][8:10]}/{t['quando'][5:7]}: {'gasto' if t['tipo'] == 'saida' else 'entrada'} "
                          f"de {self._reais(t['valor'])} em {t['onde']} ({t['categoria']}, {t['banco']}, {t['perfil']})"
                          + (", não conta no total" if t["fora_dos_totais"] else "")
                          + ("" if t["confirmada"] else ", ainda não confirmado"))
        qtd = "1 movimentação" if len(lista) == 1 else f"{len(lista)} movimentações"
        return f"{qtd} (gastos somados: {self._reais(total)}): " + "; ".join(linhas) + "."

    def _financas_saldos(self) -> str:
        d = self._financas("GET", "/saldos")
        return d["texto_para_falar"]

    def _financas_atualizar(self) -> str:
        r = self._financas("POST", "/sincronizar", tempo=90)
        if r.get("erro"):
            return f"Não atualizei: {r['erro']}."
        texto = (f"Busquei no Pluggy: {r.get('novas', 0)} movimentações novas e {r.get('confirmadas', 0)} confirmadas. "
                 "O Pluggy só pega dados novos do banco uma vez por dia.")
        if r.get("erros"):
            texto += f" Deu problema em {len(r['erros'])} banco(s): {'; '.join(r['erros'])[:200]}"
        return texto

    def _encerrar_conversa(self) -> str:
        self.pediu_encerrar = True
        return "Ok, a conversa será encerrada depois da sua resposta."
