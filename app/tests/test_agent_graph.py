"""Exercise the production graph with deterministic model and service doubles."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import PrivateAttr
from sqlalchemy.exc import SQLAlchemyError

from app.agents import agent as agent_module
from app.api.dependencies import get_agent
from app.api.main import app
from app.api.rate_limit import limiter
from app.models.vehicle import Vehicle
from app.tests.test_chat_stream import frames


class ScriptedModel(FakeMessagesListChatModel):
    _inputs: list = PrivateAttr(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self._inputs.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        response = self._generate(messages, stop=stop, **kwargs).generations[0].message
        if response.content:
            yield ChatGenerationChunk(message=AIMessageChunk(content=response.content))
        for index, call in enumerate(response.tool_calls):
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[{
                "name": call["name"], "args": json.dumps(call["args"]),
                "id": call["id"], "index": index,
            }]))


def tool_call(name="calculate_emi", args=None, call_id="emi", content=""):
    return AIMessage(content=content, tool_calls=[{
        "name": name,
        "args": args if args is not None else {"principal": 800000, "annual_rate": 8.5, "months": 60},
        "id": call_id,
    }])


@pytest.fixture
def graph_factory(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    limiter.reset()

    def build(responses, checkpointer=None):
        model = ScriptedModel(responses=responses)
        monkeypatch.setattr(agent_module, "model", model)
        return agent_module.build_agent(checkpointer), model

    yield build
    app.dependency_overrides.clear()
    limiter.reset()


def test_direct_answer_and_prompt_not_saved(graph_factory):
    graph, model = graph_factory([AIMessage(content="How can I help?")])
    result = graph.invoke({"messages": [("user", "Hello")]})
    assert result["model_call_count"] == 1
    assert [m.type for m in result["messages"]] == ["human", "ai"]
    assert isinstance(model._inputs[0][0], SystemMessage)
    assert model._inputs[0][0].content == agent_module.system_prompt


@pytest.mark.parametrize("name,args", [
    ("search_vehicles", {"request": {"brand": "Honda", "max_price": 1000000}}),
    ("get_vehicle_details", {"vehicle_id": 1}),
    ("calculate_emi", {"principal": 800000, "annual_rate": 8.5, "months": 60}),
])
def test_tools_return_to_model(graph_factory, monkeypatch, name, args):
    service = agent_module.agent_tools.vehicle_service
    monkeypatch.setattr(service, "search", lambda **kwargs: [])
    monkeypatch.setattr(service, "get_by_id", lambda vehicle_id: None)
    graph, model = graph_factory([tool_call(name, args), AIMessage(content="Result received")])
    result = graph.invoke({"messages": [("user", "Help me choose")]})
    output = result["messages"][-2]
    assert isinstance(output, ToolMessage)
    assert output.tool_call_id == "emi"
    assert output.name == name
    assert output.status == "success"
    assert result["model_call_count"] == 2
    assert model._inputs[-1][-1] == output
    assert result["messages"][-1].content == "Result received"


def test_multiple_tools_keep_call_pairing(graph_factory):
    first, second = tool_call(call_id="first"), tool_call(call_id="second")
    second.tool_calls[0]["args"]["principal"] = 400000
    first.tool_calls.extend(second.tool_calls)
    graph, _ = graph_factory([first, AIMessage(content="Compared")])
    result = graph.invoke({"messages": [("user", "Compare these loans")]})
    outputs = {m.tool_call_id: m.content for m in result["messages"] if isinstance(m, ToolMessage)}
    assert set(outputs) == {"first", "second"}
    assert outputs["first"] != outputs["second"]


@pytest.mark.parametrize("finish", [True, False])
def test_fifth_call_can_finish_but_sixth_is_blocked(graph_factory, finish):
    responses = [tool_call(call_id=str(i)) for i in range(4)]
    responses.append(AIMessage(content="Done") if finish else tool_call(call_id="last"))
    graph, model = graph_factory(responses)
    if finish:
        result = graph.invoke({"messages": [("user", "Calculate")]})
        assert result["model_call_count"] == 5
        assert result["messages"][-1].content == "Done"
    else:
        with pytest.raises(ModelCallLimitExceededError) as error:
            graph.invoke({"messages": [("user", "Calculate")]})
        assert error.value.run_count == 5
        assert error.value.run_limit == 5
    assert len(model._inputs) == 5


@pytest.mark.parametrize("async_run", [False, True])
def test_dev_can_finish_after_seven_model_calls(graph_factory, monkeypatch, async_run):
    monkeypatch.setattr(agent_module.settings, "IS_DEV", True)
    graph, model = graph_factory([
        *[tool_call(call_id=str(i)) for i in range(6)], AIMessage(content="Done"),
    ])
    payload = {"messages": [("user", "Calculate")]}
    result = asyncio.run(graph.ainvoke(payload)) if async_run else graph.invoke(payload)
    assert result["model_call_count"] == len(model._inputs) == 7
    assert result["messages"][-1].content == "Done"


@pytest.mark.parametrize("checkpointed", [False, True])
def test_counter_resets_and_history_is_not_duplicated(graph_factory, checkpointed):
    graph, _ = graph_factory([AIMessage(content="First"), AIMessage(content="Second")],
                             InMemorySaver() if checkpointed else None)
    config = {"configurable": {"thread_id": "thread"}}
    first = graph.invoke({"messages": [("user", "Remember Honda")]}, config)
    result = graph.invoke({"messages": [*first["messages"], HumanMessage(content="Which sedan?")],
                           "model_call_count": 5}, config)
    assert result["model_call_count"] == 1
    assert [m.content for m in result["messages"]] == ["Remember Honda", "First", "Which sedan?", "Second"]


def test_concurrent_checkpointed_sessions_are_isolated(graph_factory):
    graph, _ = graph_factory([AIMessage(content="Hello")], InMemorySaver())

    def run(thread):
        return graph.invoke({"messages": [("user", thread)]},
                            {"configurable": {"thread_id": thread}})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ["session-a", "session-b"]))
    assert [r["messages"][0].content for r in results] == ["session-a", "session-b"]
    assert all(r["model_call_count"] == 1 and len(r["messages"]) == 2 for r in results)


@pytest.mark.parametrize("failure", ["inventory", "emi", "search"])
def test_tool_errors_can_be_processed_by_model(graph_factory, monkeypatch, failure):
    if failure == "inventory":
        def unavailable(**kwargs):
            raise SQLAlchemyError("private database details")

        monkeypatch.setattr(agent_module.agent_tools.vehicle_service, "search", unavailable)
        call = tool_call("search_vehicles", {"request": {"brand": "Honda"}})
        expected = "Inventory is temporarily unavailable."
    elif failure == "emi":
        call = tool_call(args={"principal": -1, "annual_rate": 8, "months": 60})
        expected = "Invalid EMI request:"
    else:
        call = tool_call("search_vehicles", {"request": {"max_price": -1}})
        expected = "Error"
    graph, _ = graph_factory([call, AIMessage(content="Please retry")])
    result = graph.invoke({"messages": [("user", "Help")]})
    output = result["messages"][-2]
    assert output.status == "error"
    assert expected in output.content
    assert "private database details" not in output.content
    assert result["messages"][-1].content == "Please retry"


def test_unexpected_tool_exception_propagates(graph_factory, monkeypatch):
    def broken(**kwargs):
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(agent_module.agent_tools.finance_service, "calculate_emi", broken)
    graph, _ = graph_factory([tool_call()])
    with pytest.raises(RuntimeError, match="unexpected failure"):
        asyncio.run(graph.ainvoke({"messages": [("user", "Calculate")]}))


def test_api_followup_and_stream_use_real_graph(graph_factory):
    graph, model = graph_factory([
        AIMessage(content="What loan terms?"),
        tool_call(content="Let me calculate"),
        AIMessage(content="Here is the EMI"),
    ])
    app.dependency_overrides[get_agent] = lambda: graph
    client = TestClient(app)
    response = client.post("/api/chat", json={"message": "Loan for 8 lakh"})
    assert response.status_code == 200
    session = response.json()["session_id"]
    response = client.post("/api/chat/stream", json={
        "message": "8.5 percent for 60 months", "session_id": session,
    })
    events = frames(response)
    assert events[-1] == ("completed", {"reply": "Here is the EMI", "session_id": session})
    phases = [data["phase"] for name, data in events if name == "progress"]
    assert "tool_started" in phases and "tool_finished" in phases
    assert any(name == "delta" and data.get("reset") for name, data in events)
    assert any(name == "delta" and data.get("text") == "Here is the EMI" for name, data in events)
    assert [m.content for m in model._inputs[1] if isinstance(m, HumanMessage)] == [
        "Loan for 8 lakh", "8.5 percent for 60 months",
    ]


@pytest.mark.parametrize("tool,args,is_search", [
    ("search_vehicles", {"request": {"brand": "Honda"}}, True),
    ("get_vehicle_details", {"vehicle_id": 1}, False),
])
def test_vehicle_tool_result_reaches_dashboard(graph_factory, monkeypatch, tool, args, is_search):
    vehicle = Vehicle(id=1, brand="Honda", model="Amaze", variant="V",
                      price=867700, vehicle_type="Sedan")
    service = agent_module.agent_tools.vehicle_service
    monkeypatch.setattr(service, "search", lambda **kwargs: [vehicle])
    monkeypatch.setattr(service, "get_by_id", lambda vehicle_id: vehicle)
    graph, _ = graph_factory([tool_call(tool, args), AIMessage(content="Honda Amaze V")])
    app.dependency_overrides[get_agent] = lambda: graph
    events = frames(TestClient(app).post("/api/chat/stream", json={"message": "Honda cars"}))
    result = next(data for name, data in events
                  if name == "progress" and data["phase"] == "tool_finished")
    expected = vehicle.model_dump(mode="json")
    assert result["output"] == ([expected] if is_search else expected), (
        "Dashboard displays 'No result returned.' when the vehicle tool output is missing"
    )


def test_cli_consumes_graph_output(graph_factory, monkeypatch, capsys):
    import main

    graph, model = graph_factory([AIMessage(content="First answer"), AIMessage(content="Follow-up")])
    monkeypatch.setattr(agent_module, "build_agent", lambda: graph)
    inputs = iter(["Honda", "Which sedan?", "exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    main.main()
    assert "AI: First answer" in capsys.readouterr().out
    assert [m.content for m in model._inputs[-1] if isinstance(m, HumanMessage)] == ["Honda", "Which sedan?"]


@pytest.mark.parametrize("endpoint", ["/api/chat", "/api/chat/stream"])
def test_failed_graph_turn_preserves_history_and_reset_preserves_budget(graph_factory, endpoint):
    graph, model = graph_factory([
        AIMessage(content="Saved answer"),
        *[tool_call(call_id=str(i)) for i in range(5)],
        AIMessage(content="Recovered"),
        AIMessage(content="Fresh start"),
    ])
    app.dependency_overrides[get_agent] = lambda: graph
    client = TestClient(app)
    session = client.post("/api/chat", json={"message": "Remember Honda"}).json()["session_id"]
    response = client.post(endpoint, json={"message": "Fail this turn", "session_id": session})
    if endpoint.endswith("stream"):
        event, data = frames(response)[-1]
        assert event == "error" and data["status"] == 429
        assert data["code"] == "conversation-limit"
    else:
        assert response.status_code == 429
        assert response.headers["X-Error-Code"] == "conversation-limit"
    recovered = client.post("/api/chat", json={"message": "Continue", "session_id": session})
    assert recovered.json()["reply"] == "Recovered"
    assert [m.content for m in model._inputs[-1][1:]] == [
        "Remember Honda", "Saved answer", "Continue",
    ]
    reset = client.post("/api/chat", json={
        "message": "Start again", "session_id": session, "reset_context": True,
    })
    assert reset.json()["reply"] == "Fresh start"
    assert [m.content for m in model._inputs[-1][1:]] == ["Start again"]
    assert client.get(f"/api/chat/usage/{session}").json()["calls"] == 4
