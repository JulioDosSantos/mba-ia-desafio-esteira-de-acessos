# Nimbus · Esteira de acessos

A API transforma pedidos de RH em admissões e desligamentos nos quatro sistemas simulados do desafio. O Gemini interpreta o pedido e o código aplica a política, decide quando pedir esclarecimento e exige uma decisão humana para os acessos sensíveis.

## Arquitetura

- [Agente de extração](esteira/agente.py) usa um `LlmAgent` ADK com saída estruturada. Ele lê o histórico do pedido e as respostas do RH. O modelo fornece tipo, pessoa, time, cargo e nível.
- [Diretório](esteira/diretorio.py) confirma os campos via MCP streamable HTTP. No desligamento, o e-mail canônico vem do diretório.
- [Workflow](esteira/workflow.py) define o grafo ADK com nós para interpretação, pendências, quatro ramos por sistema, junção e conclusão.
- [Runtime](esteira/runtime.py) cria a sessão, publica pendências de `RequestInput` e entrega a decisão ao mesmo `invocation_id`. A sessão e as interrupções ficam em `var/adk.sqlite`. [Estado](esteira/estado.py) guarda a projeção HTTP e a trilha em `var/pedidos.sqlite`.
- [API FastAPI](esteira/api.py) oferece `POST /pedidos`, `POST /pedidos/{id}/respostas`, `GET /pedidos/{id}` e `GET /pedidos/{id}/trilha`.

## Garantias

| Garantia | Onde verificar |
| --- | --- |
| Acesso calculado em código | [Politica.admissao](esteira/politica.py) combina as três seções de `dados/politica.json`. O nó `preparar` transforma o resultado em tarefas para os simuladores. |
| Sensíveis só após aprovação | `consolidar` publica a pendência depois de concluir os acessos comuns. `aprovar` só leva os sensíveis à execução com `aprovado: true`. O Runtime confere o identificador ativo antes de retomar. [Workflow](esteira/workflow.py), [runtime](esteira/runtime.py). |
| Uma vez por acesso | [Cliente dos sistemas](esteira/sistemas.py) aplica a semântica de cada API. Chat usa chave de idempotência. Nuvem reconcilia a atribuição por consulta antes de repetir uma escrita de resultado incerto. |
| Quatro sistemas em paralelo | O nó `iniciar_lote` abre quatro ramos. `juntar_sistemas` usa `JoinNode` para aguardar todos. [Workflow](esteira/workflow.py). |
| Desligamento integral | `revogar_sistema` retira os recursos da pessoa identificada pelo MCP. A política define o universo de times e canais, e a nuvem é consultada pelo e-mail canônico. [Cliente dos sistemas](esteira/sistemas.py), [política](esteira/politica.py). |

A trilha guarda a extração, as perguntas, as respostas, a decisão do gestor e as chamadas aos simuladores. Cada item tem horário, etapa e detalhe.

## Como rodar

Use Python 3.12+ e uv. Copie `.env.example` para `.env` e defina `GOOGLE_API_KEY` com sua chave do Google AI Studio. `NIMBUS_GEMINI_MODEL` seleciona o modelo, com padrão `gemini-flash-latest`. O ADK está fixado em `2.2.0`.

A partir da raiz:

```sh
uv sync
```

Em três terminais na raiz, execute um comando por terminal:

```sh
uv run nimbus-sistemas
uv run nimbus-diretorio
uv run uvicorn esteira.api:app --host 127.0.0.1 --port 8000
```

A API fica em `http://localhost:8000`. O provisionamento usa o simulador local na porta 8100. O diretório MCP usa a porta 8765 e o caminho `/mcp`.

### Verificar

```sh
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
uv run nimbus-verificar --pessoa marcos.vieira@nimbus.dev --desligado
```

Rode os verificadores após os respectivos pedidos. O `POST /admin/reset` no simulador restaura os dados de partida dos quatro sistemas. Para verificar uma retomada, reinicie só a API e preserve os dois bancos em `var/`.
