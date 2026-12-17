import json
import operator
import os
import threading
import time

from datetime import datetime
from typing import Annotated, Any

from typing_extensions import TypedDict

from langchain.agents import create_agent
from langchain.tools import tool
from langchain_openai import ChatOpenAI

from langgraph.graph import StateGraph, START, END
from langgraph.types import Send


# ---------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------

# Artificial delay simulating an external API response.
# Used only to make parallel execution easier to observe.
DEMO_API_DELAY_SECONDS = 2


def log(message: str) -> None:
    """Print timestamp and thread name."""

    timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    thread = threading.current_thread().name

    print(
        f"[{timestamp}] [{thread}] {message}",
        flush=True,
    )


# ---------------------------------------------------------
# MODEL
# ---------------------------------------------------------

llm = ChatOpenAI(
    model=os.getenv("MODEL_NAME", "qwen/qwen3-4b"),
    base_url=os.getenv(
        "OPENAI_BASE_URL",
        "http://localhost:1234/v1",
    ),
    api_key=os.getenv("OPENAI_API_KEY", "lm-studio"),
    temperature=0,
    timeout=120,
    max_retries=1,
)


# ---------------------------------------------------------
# DEMONSTRATION DATA
# ---------------------------------------------------------

OFFERS = [
    {
        "id": "shop_a",
        "store": "Sklep A",
        "product": "Panasonic Lumix G80 + 12-60 mm",
        "price": 2399,
        "available": True,
        "shipping": 19,
    },
    {
        "id": "shop_b",
        "store": "Sklep B",
        "product": "Panasonic Lumix G80 + 12-60 mm",
        "price": 2299,
        "available": False,
        "shipping": 0,
    },
    {
        "id": "shop_c",
        "store": "Sklep C",
        "product": "Panasonic Lumix G80 + 12-60 mm",
        "price": 2449,
        "available": True,
        "shipping": 0,
    },
    {
        "id": "shop_d",
        "store": "Sklep D",
        "product": "Panasonic Lumix G80 + 12-60 mm",
        "price": 2350,
        "available": True,
        "shipping": 15,
    },
]


# ---------------------------------------------------------
# TOOLS
# ---------------------------------------------------------

@tool
def search_offers(goal: str) -> str:
    """Search for product offers matching the user's goal."""

    log("[TOOL] search_offers()")

    results = [
        {
            "id": offer["id"],
            "store": offer["store"],
            "product": offer["product"],
            "price": offer["price"],
        }
        for offer in OFFERS
    ]

    return json.dumps(results, ensure_ascii=False)


@tool
def get_offer_details(offer_id: str) -> str:
    """Retrieve availability and shipping cost for a specific offer."""

    log(f"[TOOL START] get_offer_details({offer_id})")

    # Simulate network latency of an external service.
    time.sleep(DEMO_API_DELAY_SECONDS)

    offer = next(
        (item for item in OFFERS if item["id"] == offer_id),
        None,
    )

    if offer is None:
        result = {
            "error": "Unknown offer",
            "offer_id": offer_id,
        }
    else:
        result = {
            "offer_id": offer_id,
            "available": offer["available"],
            "shipping": offer["shipping"],
        }

    log(f"[TOOL END] get_offer_details({offer_id})")

    return json.dumps(result, ensure_ascii=False)


# ---------------------------------------------------------
# AGENTS
# ---------------------------------------------------------

researcher_agent = create_agent(
    model=llm,
    tools=[search_offers],
    system_prompt="""
    You are a product research agent.

    Your task is to find offers matching the user's goal.

    You MUST call search_offers to retrieve the offers.
    Do not invent offers or prices.
    Do not verify availability.
    Do not select the best offer.

    After receiving the search results, summarize them
    briefly in Polish.
    """,
)


verifier_agent = create_agent(
    model=llm,
    tools=[get_offer_details],
    system_prompt="""
    You are an offer verification agent.

    You receive exactly ONE offer.

    You MUST call get_offer_details exactly once,
    using the offer_id provided in the input.

    Do not verify other offers.
    Do not guess availability or shipping costs.

    After receiving the tool result, briefly summarize
    the verification in Polish.
    """,
)


# ---------------------------------------------------------
# HELPERS
# ---------------------------------------------------------

def get_tool_payloads(
    agent_result: dict,
    tool_name: str,
) -> list[Any]:

    """Extract results returned by a specific tool."""

    payloads = []

    for message in agent_result["messages"]:

        if (
            getattr(message, "type", None) == "tool"
            and getattr(message, "name", None) == tool_name
        ):

            content = message.content

            if isinstance(content, str):
                payloads.append(json.loads(content))
            else:
                payloads.append(content)

    return payloads


def get_last_ai_message(agent_result: dict) -> str:

    """Return the last non-empty AI response."""

    for message in reversed(agent_result["messages"]):

        if (
            getattr(message, "type", None) == "ai"
            and message.content
        ):
            return str(message.content)

    return ""


# ---------------------------------------------------------
# LANGGRAPH STATE
# ---------------------------------------------------------

class DemoState(TypedDict, total=False):

    goal: str

    candidates: list[dict[str, Any]]
    research_note: str

    # Each parallel worker contributes one list element.
    # operator.add combines the lists.
    verified_offers: Annotated[
        list[dict[str, Any]],
        operator.add,
    ]

    ranking: list[dict[str, Any]]
    final_answer: str


# Each Send invocation receives only one offer.
class VerifierTask(TypedDict):

    offer: dict[str, Any]


# ---------------------------------------------------------
# GRAPH NODES
# ---------------------------------------------------------

def researcher_node(state: DemoState) -> dict:

    log("[RESEARCHER] Starting research...")

    result = researcher_agent.invoke({
        "messages": [
            {
                "role": "user",
                "content": (
                    "Find offers matching this goal:\n"
                    f"{state['goal']}"
                ),
            }
        ]
    })

    payloads = get_tool_payloads(result, "search_offers")

    if not payloads:
        raise RuntimeError(
            "Researcher did not call search_offers."
        )

    candidates = payloads[-1]

    if not isinstance(candidates, list):
        raise RuntimeError("Invalid search_offers result.")

    note = get_last_ai_message(result)

    log(f"[RESEARCHER] Found {len(candidates)} offers.")

    print("\n[RESEARCHER RESULT]")
    print(note)

    return {
        "candidates": candidates,
        "research_note": note,
    }


def dispatch_verification(state: DemoState):

    """
    FAN-OUT:
    Create one independent Verifier task for each offer.
    """

    candidates = state["candidates"]

    if not candidates:
        raise RuntimeError("No offers to verify.")

    log(
        f"[DISPATCH] Creating {len(candidates)} "
        "parallel verification tasks."
    )

    return [
        Send(
            "verifier",
            {"offer": offer},
        )
        for offer in candidates
    ]


def verifier_node(state: VerifierTask) -> dict:

    """
    One execution of this node verifies exactly one offer.
    LangGraph may execute multiple instances concurrently.
    """

    offer = state["offer"]
    offer_id = offer["id"]

    log(f"[VERIFIER START] {offer_id}")

    result = verifier_agent.invoke({
        "messages": [
            {
                "role": "user",
                "content": (
                    "Verify this offer:\n"
                    + json.dumps(
                        offer,
                        ensure_ascii=False,
                        indent=2,
                    )
                ),
            }
        ]
    })

    payloads = get_tool_payloads(
        result,
        "get_offer_details",
    )

    if not payloads:
        raise RuntimeError(
            f"Verifier did not call the tool for {offer_id}."
        )

    details = payloads[-1]

    if (
        not isinstance(details, dict)
        or details.get("offer_id") != offer_id
        or "available" not in details
        or "shipping" not in details
    ):
        raise RuntimeError(
            f"Invalid verification result for {offer_id}."
        )

    verified_offer = {
        **offer,
        "available": details["available"],
        "shipping": details["shipping"],
    }

    log(f"[VERIFIER DONE] {offer_id}")

    return {
        "verified_offers": [verified_offer]
    }


def analyst_node(state: DemoState) -> dict:

    log("[ANALYST] Comparing offers...")

    verified = state.get("verified_offers", [])

    eligible = []

    for offer in verified:

        if (
            offer.get("available") is True
            and offer.get("shipping") is not None
        ):

            eligible.append({
                **offer,
                "total_price": (
                    offer["price"] + offer["shipping"]
                ),
            })

    ranking = sorted(
        eligible,
        key=lambda offer: offer["total_price"],
    )

    unavailable = [
        offer["store"]
        for offer in verified
        if offer.get("available") is False
    ]

    lines = [
        "Ranking dostępnych, zweryfikowanych ofert "
        "(cena + dostawa):"
    ]

    if not ranking:

        lines.append("Nie znaleziono dostępnej oferty.")

    else:

        for i, offer in enumerate(ranking, start=1):

            lines.append(
                f"{i}. {offer['store']}: "
                f"{offer['price']} + {offer['shipping']} "
                f"= {offer['total_price']} PLN"
            )

        best = ranking[0]

        lines.append(
            f"\nRekomendacja: {best['store']} "
            f"({best['total_price']} PLN)."
        )

    if unavailable:

        lines.append(
            "\nPominięto niedostępne oferty: "
            + ", ".join(unavailable)
        )

    if len(verified) != len(state["candidates"]):

        lines.append(
            "\nUWAGA: Nie wszystkie oferty zostały zweryfikowane."
        )

    final_answer = "\n".join(lines)

    print("\n[ANALYST RESULT]")
    print(final_answer)

    return {
        "ranking": ranking,
        "final_answer": final_answer,
    }


# ---------------------------------------------------------
# GRAPH
# ---------------------------------------------------------

builder = StateGraph(DemoState)

builder.add_node("researcher", researcher_node)
builder.add_node("verifier", verifier_node)
builder.add_node("analyst", analyst_node)

builder.add_edge(START, "researcher")

# Dynamic fan-out: one Send per candidate.
builder.add_conditional_edges(
    "researcher",
    dispatch_verification,
)

# Fan-in: Analyst runs after all Verifier tasks finish.
builder.add_edge("verifier", "analyst")

builder.add_edge("analyst", END)

workflow = builder.compile()


# ---------------------------------------------------------
# EXECUTION
# ---------------------------------------------------------

if __name__ == "__main__":

    goal = (
        "Znajdź najtańszą dostępną ofertę zakupu "
        "nowego Panasonic Lumix G80 z obiektywem 12-60 mm. "
        "Uwzględnij koszt dostawy."
    )

    print("\n=== LANGGRAPH WORKFLOW ===")
    print(workflow.get_graph().draw_mermaid())

    print("\n=== EXECUTION ===")

    start_time = time.perf_counter()
    final_answer = None

    for event in workflow.stream(
        {
            "goal": goal,
            "verified_offers": [],
        },
        stream_mode="updates",
        config={
            "recursion_limit": 10,
            "max_concurrency": 4,
        },
    ):

        for node_name, update in event.items():

            log(
                f"[LANGGRAPH] Completed: {node_name}; "
                f"updated: {list(update.keys())}"
            )

            if "final_answer" in update:
                final_answer = update["final_answer"]

    elapsed = time.perf_counter() - start_time

    print("\n=== FINAL RESULT ===")
    print(final_answer)

    print(f"\nTotal execution time: {elapsed:.2f} seconds")
