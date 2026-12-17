import json
import os
from typing import Any

from typing_extensions import TypedDict

from langchain.agents import create_agent
from langchain.tools import tool
from langchain_openai import ChatOpenAI

from langgraph.graph import StateGraph, START, END


# ---------------------------------------------------------
# MODEL
# ---------------------------------------------------------

llm = ChatOpenAI(
    model=os.getenv("MODEL_NAME", "qwen/qwen3-4b"),
    base_url=os.getenv("OPENAI_BASE_URL", "http://localhost:1234/v1"),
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

    print("\n[TOOL] search_offers()")

    # Static demonstration dataset.
    # In a real system this could call an API or search engine.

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

    print(f"\n[TOOL] get_offer_details({offer_id})")

    offer = next(
        (item for item in OFFERS if item["id"] == offer_id),
        None,
    )

    if offer is None:
        return json.dumps({
            "error": "Unknown offer",
            "offer_id": offer_id,
        })

    result = {
        "offer_id": offer_id,
        "available": offer["available"],
        "shipping": offer["shipping"],
    }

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

    You receive a list of offers that need verification.

    You MUST call get_offer_details separately for EVERY
    offer_id in the provided list.

    Do not skip any offer.
    Do not call the tool for IDs outside the provided list.
    Do not guess availability or shipping costs.

    After receiving the results, summarize the verification
    in Polish.

    Do not calculate total prices.
    Do not select the best offer.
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

    verified_offers: list[dict[str, Any]]
    verification_note: str
    verification_round: int

    ranking: list[dict[str, Any]]
    final_answer: str


MAX_VERIFICATION_ROUNDS = 2
SIMULATE_MISSING_RESULT_ONCE = True

# ---------------------------------------------------------
# GRAPH NODES
# ---------------------------------------------------------

def researcher_node(state: DemoState) -> dict:

    print("\n[RESEARCHER AGENT] Starting research...")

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

    print("\n[RESEARCHER RESULT]")
    print(note)

    print(f"\nFound {len(candidates)} candidates.")

    return {
        "candidates": candidates,
        "research_note": note,
    }


def verifier_node(state: DemoState) -> dict:

    print("\n[VERIFIER AGENT] Starting verification...")

    previously_verified = state.get("verified_offers", [])

    verified_by_id = {
        offer["id"]: offer
        for offer in previously_verified
    }

    pending = [
        offer
        for offer in state["candidates"]
        if offer["id"] not in verified_by_id
    ]

    if not pending:
        return {
            "verification_round": state.get(
                "verification_round", 0
            )
        }

    round_number = state.get("verification_round", 0) + 1

    print(f"Verification round: {round_number}")
    print(f"Offers to verify: {len(pending)}")

    result = verifier_agent.invoke({
        "messages": [
            {
                "role": "user",
                "content": (
                    "Verify the following offers.\n"
                    "Call get_offer_details for every listed offer.\n\n"
                    + json.dumps(
                        pending,
                        ensure_ascii=False,
                        indent=2,
                    )
                ),
            }
        ]
    })

    details = get_tool_payloads(result, "get_offer_details")

    if round_number == 1 and SIMULATE_MISSING_RESULT_ONCE:
        print(
            "\n[DEMO] Simulating missing verification result "
            "for shop_c."
        )

        details = [
            detail
            for detail in details
            if detail.get("offer_id") != "shop_c"
        ]

    pending_by_id = {
        offer["id"]: offer
        for offer in pending
    }

    for detail in details:

        if not isinstance(detail, dict):
            continue

        offer_id = detail.get("offer_id")

        if offer_id not in pending_by_id:
            continue

        if "available" not in detail or "shipping" not in detail:
            continue

        candidate = pending_by_id[offer_id]

        verified_by_id[offer_id] = {
            **candidate,
            "available": detail["available"],
            "shipping": detail["shipping"],
        }

    verified = [
        verified_by_id[offer["id"]]
        for offer in state["candidates"]
        if offer["id"] in verified_by_id
    ]

    note = get_last_ai_message(result)

    print("\n[VERIFIER RESULT]")
    print(note)

    print(
        f"\nVerified: {len(verified)} "
        f"/ {len(state['candidates'])}"
    )

    return {
        "verified_offers": verified,
        "verification_note": note,
        "verification_round": round_number,
    }


def route_after_verification(state: DemoState) -> str:

    candidate_ids = {
        offer["id"]
        for offer in state["candidates"]
    }

    verified_ids = {
        offer["id"]
        for offer in state.get("verified_offers", [])
    }

    missing = candidate_ids - verified_ids

    if not missing:
        print("\n[ROUTER] All offers verified.")
        return "analyst"

    if state.get("verification_round", 0) < MAX_VERIFICATION_ROUNDS:

        print(
            "\n[ROUTER] Missing verification for: "
            f"{sorted(missing)}"
        )

        print("[ROUTER] Sending task back to Verifier.")

        return "verifier"

    print("\n[ROUTER] Maximum verification rounds reached.")
    print("[ROUTER] Continuing with partial results.")

    return "analyst"


def analyst_node(state: DemoState) -> dict:

    print("\n[ANALYST] Comparing offers...")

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

    candidate_ids = {
        offer["id"]
        for offer in state["candidates"]
    }

    verified_ids = {
        offer["id"]
        for offer in verified
    }

    missing = candidate_ids - verified_ids

    unavailable = [
        offer["store"]
        for offer in verified
        if offer.get("available") is False
    ]

    if not ranking:

        lines = ["Nie znaleziono dostępnej oferty."]

    else:

        lines = [
            "Ranking dostępnych, zweryfikowanych ofert "
            "(cena + dostawa):"
        ]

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

    if missing:

        lines.append(
            "\nUWAGA: Nie udało się zweryfikować ofert: "
            + ", ".join(sorted(missing))
            + ". Ranking jest niepełny."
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
builder.add_edge("researcher", "verifier")

builder.add_conditional_edges(
    "verifier",
    route_after_verification,
    {
        "verifier": "verifier",
        "analyst": "analyst",
    },
)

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

    final_answer = None

    for event in workflow.stream(
        {"goal": goal},
        stream_mode="updates",
        config={"recursion_limit": 10},
    ):

        for node_name, update in event.items():

            print(
                f"\n[LANGGRAPH] Completed: {node_name}; "
                f"updated: {list(update.keys())}"
            )

            if "final_answer" in update:
                final_answer = update["final_answer"]

    print("\n=== FINAL RESULT ===")
    print(final_answer)
