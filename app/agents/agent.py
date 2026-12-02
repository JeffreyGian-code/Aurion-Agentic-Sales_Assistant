from app import config as settings
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig, RunnableLambda
from langchain_openrouter import ChatOpenRouter
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from app.tools.agent_tools import AgentTools
from app.prompts.prompt_loader import load_prompt

agent_tools = AgentTools()
system_prompt = load_prompt("vehicle_assistant.md")
MODEL_CALL_LIMIT = 5

model = ChatOpenRouter(
    model="nvidia/nemotron-3.5-lightning:free",
    base_url="https://openrouter.ai/api/v1",
    temperature=0.3,
    request_timeout=30000,
    max_retries=0,
    streaming=True,
)

class VehicleAssistantState(MessagesState):
    model_call_count: int


def build_agent(checkpointer=None):
    tools = agent_tools.get_tools()
    bound_model = model.bind_tools(tools)

    def initialize_turn(state: VehicleAssistantState):
        return {"model_call_count": 0}

    def model_input(state: VehicleAssistantState):
        count = state["model_call_count"]
        if not settings.IS_DEV and count >= MODEL_CALL_LIMIT:
            raise ModelCallLimitExceededError(
                thread_count=count,
                run_count=count,
                thread_limit=None,
                run_limit=MODEL_CALL_LIMIT,
            )
        # The prompt is input to the model, not part of persisted history.
        return [SystemMessage(content=system_prompt), *state["messages"]]

    def call_model(state: VehicleAssistantState, config: RunnableConfig):
        response = bound_model.invoke(model_input(state), config=config)
        return {"messages": [response], "model_call_count": state["model_call_count"] + 1}

    async def acall_model(state: VehicleAssistantState, config: RunnableConfig):
        response = await bound_model.ainvoke(model_input(state), config=config)
        return {"messages": [response], "model_call_count": state["model_call_count"] + 1}

    graph = StateGraph(VehicleAssistantState)
    graph.add_node("initialize_turn", initialize_turn)
    graph.add_node("model", RunnableLambda(call_model, afunc=acall_model))
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "initialize_turn")
    graph.add_edge("initialize_turn", "model")
    graph.add_conditional_edges("model", tools_condition, {"tools": "tools", END: END})
    graph.add_edge("tools", "model")
    return graph.compile(checkpointer=checkpointer)


agent = build_agent()
