# LangGraph architecture

This document explains the agent orchestration used by the Vehicle Sales
Assistant and how its explicit graph connects to the API and storage layers.

## Implementation status

[`app/agents/agent.py`](../app/agents/agent.py) defines and compiles a LangGraph
`StateGraph` with `initialize_turn`, `model`, and `tools` nodes. It replaces
LangChain's `create_agent` with explicit routing and model-call counting.

The current agent uses `ChatOpenRouter` with
`nvidia/nemotron-3.5-lightning:free`, temperature `0.3`, streaming enabled,
and provider retries disabled. The system prompt comes from
[`vehicle_assistant.md`](../app/prompts/vehicle_assistant.md).

## Application architecture

```mermaid
flowchart TD
    UI[React frontend] --> API[FastAPI chat routes]
    API <--> Sessions[(SQLite conversation store)]
    API --> Agent[Compiled StateGraph]
    CLI[CLI: main.py] --> Agent
    Agent <--> Model[ChatOpenRouter model]
    Prompt[Vehicle assistant system prompt] --> Agent
    Agent --> Tools[Structured tools]
    Tools --> Vehicles[VehicleService]
    Tools --> Finance[FinanceService]
    Vehicles --> Repo[PostgresVehicleRepository]
    Repo --> Inventory[(PostgreSQL vehicle catalogue)]
    Finance --> EMI[EMI calculation]
```

LangGraph provides the execution workflow around the model and tools. Vehicle
queries remain behind the service and repository layers; the model does not
run SQL. SQLite stores conversations and request bookkeeping, while PostgreSQL
stores vehicle inventory.

| Component | Responsibility | Source |
| --- | --- | --- |
| Agent factory | Configure model, prompt, tools, call limit and optional checkpointing | [`agent.py`](../app/agents/agent.py) |
| API dependency | Cache the API agent built without a checkpointer | [`dependencies.py`](../app/api/dependencies.py) |
| Chat routes | Invoke the agent, adapt streaming events and validate the final reply | [`chat.py`](../app/api/routes/chat.py) |
| Conversation store | Enforce ownership, usage budgets, leases and request receipts; save completed history | [`chat_usage.py`](../app/api/chat_usage.py) |
| Tool adapters | Validate model arguments and call services | [`agent_tools.py`](../app/tools/agent_tools.py) |
| CLI | Keep successful conversation history locally and invoke the agent | [`main.py`](../main.py) |

## Current model and tool loop

The following diagram describes the model/tool loop. Each model invocation
first checks the per-turn model-call limit.

```mermaid
flowchart TD
    Input[Conversation history plus new user message] --> Model[Call model with system prompt and tool definitions]
    Model --> Decision{Assistant requests tools?}
    Decision -->|Yes| Tools[Execute requested tools]
    Tools --> Results[Add tool results to messages]
    Results --> Model
    Decision -->|No| Output[Return messages containing final assistant reply]
```

The model selects among three tools:

| Tool | Execution path | Result |
| --- | --- | --- |
| `search_vehicles` | `VehicleService` -> repository -> PostgreSQL | Ordered shortlist of up to three models, or variants for a specific model |
| `get_vehicle_details` | `VehicleService` -> repository -> PostgreSQL | Vehicle details or a vehicle-not-found message |
| `calculate_emi` | `FinanceService` | Monthly EMI, total payment and total interest |

Tool-call IDs connect each assistant tool request to its corresponding tool
result. The model reads those results before producing an answer or requesting
another tool. A guard in the model node limits each invocation to five model
calls, raising `ModelCallLimitExceededError` before a sixth. This limit is separate
from the API's daily session budget and per-IP rate limit.

Inventory database failures are converted to `ToolException` messages handled
by the structured tools. EMI argument validation has a dedicated error
message. Other validation and execution failures follow the agent and API
error paths; not every exception becomes a successful tool result.

## Conversation lifecycle and streaming

```mermaid
sequenceDiagram
    participant Client
    participant API as FastAPI chat route
    participant Store as SQLite session store
    participant Graph as Agent graph
    participant Model as OpenRouter model
    participant Tool as Vehicle or finance tool
    Client->>API: Message, session and request identifiers
    API->>Store: Verify ownership, receipt, budget and lease
    Store-->>API: Last committed history and turn configuration
    API->>Graph: History plus new user message
    Graph->>Model: System prompt, messages and tool definitions
    Model-->>Graph: Tool call
    Graph->>Tool: Validated arguments
    Tool-->>Graph: Result paired with tool-call ID
    Graph->>Model: Messages including tool result
    Model-->>Graph: Final assistant answer
    Graph-->>API: Final messages
    API->>Store: Commit completed history and reply
    API-->>Client: Reply and session ID
```

The API calls `build_agent()` without a checkpointer. Each turn loads the last
committed SQLite history, adds the new user message, and supplies `thread_id`
through invocation configuration. Passing a thread ID does not itself enable
graph persistence. A successful turn commits its messages and reply together;
a failed turn releases its lease without replacing committed history.
Resetting context does not renew the daily usage budget. Request receipts
allow completed retries to return a cached reply.

The module-level agent, API and CLI all disable checkpointing by default.
Explicit callers can supply a checkpointer, such as `InMemorySaver`, to
`build_agent`. The CLI keeps history in a local list and updates it after a
successful reply.

`POST /api/chat` uses `ainvoke` (with a synchronous fallback). The streaming
endpoint uses `astream_events(..., version="v2")` and translates events into
the existing SSE contract:

- `started`: identifies the session.
- `progress`: reports model processing, tool execution and answer writing.
- `delta`: delivers text; a reset clears an earlier preamble when a new model
  call starts after text has already streamed.
- `completed`: supplies the validated final reply after persistence succeeds.
- `error`: reports a terminal failure.

Only the root graph's `on_chain_end` event triggers completion. Intermediate
node endings do not commit history. The route also manages heartbeats,
timeouts, cancellation and lease cleanup. `final_reply` extracts the last
assistant message and rejects empty or incomplete output.

## Explicit StateGraph flow

The application defines this graph while preserving the existing API, tools
and persistence boundaries:

```mermaid
flowchart TD
    Start([START]) --> Init[initialize_turn: reset model_call_count]
    Init --> Limit{Already made five model calls?}
    Limit -->|Yes| Error[Raise ModelCallLimitExceededError]
    Limit -->|No| Model[model: invoke bound model and increment count]
    Model --> Route{Tool calls present?}
    Route -->|Yes| Tools[tools: ToolNode]
    Tools --> Limit
    Route -->|No| End([END])
```

The limit decision represents a guard inside the model node, rather
than an additional graph node. The fifth call may return a final answer. If
another call is needed, the guard blocks the sixth.

The state is deliberately small:

```python
from langgraph.graph import MessagesState


class VehicleAssistantState(MessagesState):
    model_call_count: int
```

| State field | Meaning | Update rule |
| --- | --- | --- |
| `messages` | User and assistant messages, tool calls and tool results | Inherited `add_messages` reducer appends messages and updates matching message IDs |
| `model_call_count` | Model invocations during this turn | Reset to zero at turn start, then incremented per call |

`initialize_turn` resets the counter without clearing messages. The `model`
node prepends the existing system prompt for each invocation, uses the model
bound to the three tools, and returns only the new assistant message and
updated count. The prompt is not appended to saved history. `ToolNode` runs
the existing tools, retaining their validation, error handling and call IDs.

Preferences, budget, selected vehicles, search results and EMI inputs remain
available through messages. The design does not add duplicate structured
fields or a separate final-reply field. Model instances, tools, services and
the prompt remain dependencies. Ownership, request IDs, leases, usage budgets
and cached replies remain in the API/session layer. Thread IDs remain
invocation configuration, and streaming progress remains event handling.

`build_agent(checkpointer=None)` returns a compiled graph exposing `invoke`,
`ainvoke` and `astream_events`. Separate synchronous and asynchronous model
functions forward invocation configuration so tracing and streaming events
remain attached to the graph run.
Production checkpointing remains disabled so SQLite stays authoritative.
Optional checkpointing remains available to explicit callers.

## Refactor verification and future extension

The regression suite uses deterministic model and service doubles to
check direct answers, all three tools, multiple tool-call/result pairs, the
fifth/sixth-call boundary, counter reset and concurrent session isolation.
It also covers follow-up history without duplication, tool errors, CLI and
API output, streaming resets and completion, timeouts, disconnects, failed-turn
history preservation, and context reset without a renewed daily budget.

Graph-specific coverage lives in
[`test_agent_graph.py`](../app/tests/test_agent_graph.py); existing API,
streaming and usage tests cover the surrounding lifecycle. Run backend
regressions against a separate test database; live model evaluations remain
opt-in.

No planner or extra model call is introduced by this design. A future
planning feature can extend the state and insert nodes once its behavior and
persistence needs are defined. No frontend change, public API change or
database migration is required for this refactor.
