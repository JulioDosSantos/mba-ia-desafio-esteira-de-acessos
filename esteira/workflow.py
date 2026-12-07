"""Grafo ADK, com política determinística e ramos por sistema."""

from dataclasses import asdict
import re
import unicodedata
from uuid import uuid4

from google.adk.events.request_input import RequestInput
from google.adk.workflow import START, JoinNode, Workflow, node
from pydantic import BaseModel, StrictBool

from .politica import Acesso


SISTEMAS = ("email", "github", "chat", "nuvem")


class DadoRH(BaseModel):
    texto: str


class DecisaoGestor(BaseModel):
    aprovado: StrictBool


def _email_admissao(pessoa: str) -> str:
    nomes = unicodedata.normalize("NFKD", pessoa.casefold()).split()
    primeiro, ultimo = (re.sub(r"[^a-z0-9]", "", nome) for nome in (nomes[0], nomes[-1]))
    if not primeiro or not ultimo:
        raise ValueError("Nome não pode ser usado para formar o e-mail.")
    return f"{primeiro}.{ultimo}@nimbus.dev"


def _mensagem(campo: str, pessoa: str | None) -> str:
    nome = pessoa or "a pessoa do pedido"
    perguntas = {
        "tipo": "O pedido é de admissão ou desligamento?",
        "pessoa": "Qual é o nome completo ou o e-mail da pessoa?",
        "time": f"Qual é o time de {nome}?",
        "cargo": f"Qual é o cargo de {nome}?",
        "nivel": f"Qual é o nível de {nome}?",
    }
    return perguntas[campo]


def criar_workflow(store, extrator, diretorio, politica, sistemas):
    @node
    async def preparar(ctx):
        pedido_id = ctx.session.id
        bruto = await extrator.extrair(ctx.state["historia"])
        store.auditar(pedido_id, "pedido_extraido", bruto)
        pedido, faltantes, gestor = await diretorio.validar(bruto)
        if faltantes:
            campo = faltantes[0]
            ctx.route = "dado"
            return {
                "id": str(uuid4()), "tipo": "dado_faltante", "campo": campo,
                "mensagem": _mensagem(campo, pedido.get("pessoa")),
            }
        store.atualizar(pedido_id, pedido={k: v for k, v in pedido.items() if k != "email"})
        if pedido["tipo"] == "desligamento":
            ctx.route = "executar"
            return {"modo": "revogar", "email": pedido["email"], "acessos": []}
        email = _email_admissao(pedido["pessoa"])
        comuns, sensiveis = politica.admissao(pedido["time"], pedido["nivel"])
        ctx.state["sensiveis"] = [asdict(acesso) for acesso in sensiveis]
        ctx.state["gestor"] = gestor
        ctx.route = "executar"
        return {"modo": "comuns", "email": email, "acessos": [asdict(acesso) for acesso in comuns]}

    @node(rerun_on_resume=True)
    async def perguntar(ctx, node_input):
        chave = node_input["id"]
        if chave in ctx.resume_inputs:
            resposta = DadoRH.model_validate(ctx.resume_inputs[chave])
            ctx.state["historia"] = [*ctx.state["historia"], {
                "pergunta": node_input["mensagem"], "campo": node_input["campo"],
                "texto": resposta.texto,
            }]
            store.auditar(ctx.session.id, "resposta_rh", resposta.model_dump())
            return ctx.state["historia"]
        return RequestInput(
            interrupt_id=chave, message=node_input["mensagem"],
            payload=node_input, response_schema=DadoRH,
        )

    @node
    async def iniciar_lote(ctx, node_input):
        return node_input

    def ramo(sistema):
        @node(name=f"ramo_{sistema}")
        async def operar(ctx, node_input):
            pedido_id = ctx.session.id

            def auditar(etapa, detalhe):
                store.auditar(pedido_id, etapa, detalhe)

            if node_input["modo"] == "revogar":
                acessos = await sistemas.revogar_sistema(
                    sistema, node_input["email"], politica, auditar, pedido_id,
                )
            else:
                acessos = await sistemas.aplicar_sistema(
                    sistema, node_input["email"],
                    [Acesso(**registro) for registro in node_input["acessos"]],
                    auditar, pedido_id,
                )
            return {"modo": node_input["modo"], "email": node_input["email"], "acessos": acessos}

        return operar

    @node
    async def consolidar(ctx, node_input):
        pedido_id = ctx.session.id
        lotes = [node_input[f"ramo_{sistema}"] for sistema in SISTEMAS]
        primeiro = lotes[0]
        acessos = store.consultar(pedido_id)["acessos"]
        grupo = "revogados" if primeiro["modo"] == "revogar" else "criados"
        acessos[grupo].extend(acesso for lote in lotes for acesso in lote["acessos"])
        store.atualizar(pedido_id, acessos=acessos)
        sensiveis = ctx.state.get("sensiveis", [])
        if primeiro["modo"] == "comuns" and sensiveis:
            gestor = ctx.state["gestor"]
            ctx.route = "aprovar"
            return {
                "id": str(uuid4()), "tipo": "aprovacao",
                "mensagem": f"{gestor['nome']} deve decidir sobre os acessos sensíveis.",
                "gestor": gestor, "acessos": sensiveis, "email": primeiro["email"],
            }
        ctx.route = "fim"
        return {"lote": primeiro["modo"]}

    @node(rerun_on_resume=True)
    async def aprovar(ctx, node_input):
        chave = node_input["id"]
        if chave in ctx.resume_inputs:
            decisao = DecisaoGestor.model_validate(ctx.resume_inputs[chave])
            store.auditar(ctx.session.id, "decisao_gestor", {
                "gestor": node_input["gestor"], "aprovado": decisao.aprovado,
            })
            ctx.route = "executar" if decisao.aprovado else "fim"
            return {
                "modo": "sensiveis", "email": node_input["email"],
                "acessos": node_input["acessos"],
            }
        publico = {k: valor for k, valor in node_input.items() if k != "email"}
        return RequestInput(
            interrupt_id=chave, message=node_input["mensagem"],
            payload=publico, response_schema=DecisaoGestor,
        )

    @node
    async def concluir(ctx):
        pedido_id = ctx.session.id
        store.auditar(pedido_id, "conclusao", {"situacao": "concluido"})
        return store.atualizar(pedido_id, situacao="concluido", pendencia=None)

    juntar = JoinNode(name="juntar_sistemas")
    return Workflow(name="provisionamento", edges=[
        (START, preparar),
        (preparar, {"dado": perguntar, "executar": iniciar_lote}),
        (perguntar, preparar),
        *((iniciar_lote, ramo(sistema), juntar) for sistema in SISTEMAS),
        (juntar, consolidar),
        (consolidar, {"aprovar": aprovar, "fim": concluir}),
        (aprovar, {"executar": iniciar_lote, "fim": concluir}),
    ])
