"""Adapta pedidos HTTP e respostas humanas ao Runner persistente do ADK."""

import asyncio
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv
from google.adk.apps.app import App, ResumabilityConfig
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import ValidationError

from .agente import Extrator
from .diretorio import Diretorio
from .estado import PendenciaInvalida, RespostaInvalida, ServicoIndisponivel, Store
from .politica import Politica
from .sistemas import Sistemas
from .workflow import DadoRH, DecisaoGestor, criar_workflow


RAIZ = Path(__file__).resolve().parents[1]
APP = "nimbus_esteira"
USUARIO = "rh"
FUNCAO = "adk_request_input"


class Runtime:
    def __init__(self, pasta=None, *, extrator=None, diretorio=None, sistemas=None):
        load_dotenv(RAIZ / ".env")
        modo = Path(pasta) if pasta is not None else RAIZ / "var"
        modo.mkdir(parents=True, exist_ok=True)
        self.store = Store(modo / "pedidos.sqlite")
        self.sessoes = SqliteSessionService(str(modo / "adk.sqlite"))
        self.http = httpx.AsyncClient(
            base_url="http://127.0.0.1:8100", trust_env=False, follow_redirects=False, timeout=6,
        )
        self._usa_gemini = extrator is None
        if self._usa_gemini:
            os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "FALSE"
        self.extrator = extrator or Extrator()
        self.workflow = criar_workflow(
            self.store, self.extrator, diretorio or Diretorio(),
            Politica.carregar(RAIZ / "dados" / "politica.json"), sistemas or Sistemas(self.http),
        )
        self.runner = Runner(
            app=App(
                name=APP, root_agent=self.workflow,
                resumability_config=ResumabilityConfig(is_resumable=True),
            ),
            session_service=self.sessoes,
        )
        self.lock = asyncio.Lock()

    async def aclose(self):
        await self.http.aclose()
        await self.runner.close()

    async def consultar(self, pedido_id):
        return self.store.consultar(pedido_id)

    async def trilha(self, pedido_id):
        return self.store.trilha(pedido_id)

    async def abrir(self, texto):
        if self._usa_gemini and not os.getenv("GOOGLE_API_KEY"):
            raise ServicoIndisponivel
        async with self.lock:
            pedido_id = self.store.criar()
            await self.sessoes.create_session(
                app_name=APP, user_id=USUARIO, session_id=pedido_id,
                state={"historia": [{"texto": texto}]},
            )
            self.store.auditar(pedido_id, "pedido_aberto", {"texto": texto})
            mensagem = types.Content(role="user", parts=[types.Part(text=texto)])
            return await self._executar(pedido_id, mensagem)

    async def responder(self, pedido_id, pendencia_id, resposta_dict):
        async with self.lock:
            pendencia = self.store.consultar(pedido_id)["pendencia"]
            if not pendencia or pendencia["id"] != pendencia_id:
                raise PendenciaInvalida
            modelo = DadoRH if pendencia["tipo"] == "dado_faltante" else DecisaoGestor
            try:
                resposta = modelo.model_validate(resposta_dict, extra="forbid")
                if isinstance(resposta, DadoRH) and not resposta.texto.strip():
                    raise ValueError
            except (ValueError, ValidationError):
                raise RespostaInvalida from None
            sessao = await self.sessoes.get_session(
                app_name=APP, user_id=USUARIO, session_id=pedido_id,
            )
            anterior = next((
                evento for evento in reversed(sessao.events)
                if any(call.name == FUNCAO and call.id == pendencia_id for call in evento.get_function_calls())
            ), None) if sessao else None
            if anterior is None:
                raise ServicoIndisponivel
            self.store.atualizar(pedido_id, pendencia=None)
            mensagem = types.Content(role="user", parts=[types.Part(
                function_response=types.FunctionResponse(
                    id=pendencia_id, name=FUNCAO, response=resposta.model_dump(),
                ),
            )])
            return await self._executar(pedido_id, mensagem, anterior.invocation_id)

    async def _executar(self, pedido_id, mensagem, invocation_id=None):
        try:
            async for evento in self.runner.run_async(
                user_id=USUARIO, session_id=pedido_id, invocation_id=invocation_id,
                new_message=mensagem,
            ):
                for call in evento.get_function_calls():
                    if call.name != FUNCAO:
                        continue
                    pendencia = call.args["payload"]
                    self.store.auditar(pedido_id, "pendencia", pendencia)
                    self.store.atualizar(
                        pedido_id, situacao="aguardando_resposta", pendencia=pendencia,
                    )
        except Exception as error:
            self.store.auditar(pedido_id, "falha_execucao", {"tipo": type(error).__name__})
            self.store.atualizar(pedido_id, situacao="falhou", pendencia=None)
            raise ServicoIndisponivel from None
        return self.store.consultar(pedido_id)
