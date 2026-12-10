"""Build the graph with PostgreSQL checkpoints."""

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.graph.nodes import AuditNodes, finalize, human_approval_gate
from app.graph.state import AuditState

type AuditGraph = CompiledStateGraph[AuditState, None, AuditState, AuditState]


def build_graph(nodes: AuditNodes, checkpointer: AsyncPostgresSaver) -> AuditGraph:
    graph: StateGraph[AuditState, None, AuditState, AuditState] = StateGraph(AuditState)
    graph.add_node("inspect", nodes.inspect)
    graph.add_node("sandbox", nodes.run_sandbox)
    graph.add_node("retrieve", nodes.retrieve)
    graph.add_node("classify", nodes.classify)
    graph.add_node("human_approval", human_approval_gate)
    graph.add_node("finalize", finalize)
    stages = [
        START,
        "inspect",
        "sandbox",
        "retrieve",
        "classify",
        "human_approval",
        "finalize",
        END,
    ]
    for source, target in zip(stages, stages[1:], strict=False):
        graph.add_edge(source, target)
    return graph.compile(checkpointer=checkpointer)
