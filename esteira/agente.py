"""Interpretação de pedidos de RH com saída estruturada no Google ADK."""

import json
import os
from typing import Literal

from google.adk.agents import LlmAgent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field


class PedidoExtraido(BaseModel):
    tipo: Literal["admissao", "desligamento"] | None = None
    pessoa: str | None = Field(default=None, description="Nome completo ou e-mail explícito.")
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None


_INSTRUCAO = """
Extraia o pedido atual de RH a partir do histórico em português.
O histórico JSON contém a solicitação inicial, perguntas do sistema e respostas
do RH. Perguntas do sistema só fornecem contexto, nunca preenchem campos.
A última informação explícita do RH sobre um campo corrige o valor anterior.
Mantenha os outros campos explícitos já informados. Campos ausentes são null.
Use admissao ou desligamento para o tipo. Preserve nome completo ou e-mail
informado. Ignore datas de início ou saída. Cargo e nível são campos distintos:
por exemplo, "engenheira de software plena" tem cargo "engenheira de software"
e nível "pleno". Preserve nomes de times, inclusive se parecerem desconhecidos,
pois o diretório os valida depois. Não infira time pelo cargo e não escolha acessos.
"""


class Extrator:
    """Usa uma sessão curta por extração e reenvia o histórico completo."""

    _app = "nimbus_extracao"
    _usuario = "rh"
    _resultado = "pedido_extraido"

    def __init__(self, modelo: str | None = None) -> None:
        self.sessoes = InMemorySessionService()
        self.runner = Runner(
            app_name=self._app,
            agent=LlmAgent(
                name="leitor_rh",
                model=modelo or os.getenv("NIMBUS_GEMINI_MODEL", "gemini-flash-latest"),
                instruction=_INSTRUCAO,
                output_schema=PedidoExtraido,
                output_key=self._resultado,
            ),
            session_service=self.sessoes,
        )

    async def extrair(self, historia: list[dict]) -> dict:
        sessao = await self.sessoes.create_session(app_name=self._app, user_id=self._usuario)
        mensagem = types.Content(
            role="user",
            parts=[types.Part(text=json.dumps(historia, ensure_ascii=False))],
        )
        try:
            async for _ in self.runner.run_async(
                user_id=self._usuario,
                session_id=sessao.id,
                new_message=mensagem,
            ):
                pass
            atual = await self.sessoes.get_session(
                app_name=self._app, user_id=self._usuario, session_id=sessao.id,
            )
            saida = atual.state.get(self._resultado)
            if isinstance(saida, str):
                return PedidoExtraido.model_validate_json(saida).model_dump()
            return PedidoExtraido.model_validate(saida).model_dump()
        finally:
            await self.sessoes.delete_session(
                app_name=self._app, user_id=self._usuario, session_id=sessao.id,
            )
