import json
import os
from typing import Any
from typing_extensions import TypedDict

from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, START, END


# --- Model ---

llm = ChatOpenAI(
    model=os.getenv("MODEL_NAME", "qwen/qwen3.5-2b"),
    base_url=os.getenv(
        "OPENAI_BASE_URL",
        "http://localhost:1234/v1"
    ),
    api_key=os.getenv("OPENAI_API_KEY", "lm-studio"),
    temperature=0,
    timeout=120,
    max_retries=1,
)


def ask_llm(system_prompt: str, user_prompt: str) -> str:
    """Proste wywołanie modelu."""
    response = llm.invoke([
        ("system", system_prompt),
        ("human", user_prompt),
    ])
    return str(response.content).strip()


# --- Dane demonstracyjne ---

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

def search_offers(goal: str) -> list[dict[str, Any]]:
    """Symulacja wyszukiwarki ofert."""

    print("  [FUNCTION] search_offers()")

    # W naszym demonstracyjnym katalogu wszystkie
    # oferty dotyczą tego samego produktu.
    return [
        {
            key: offer[key]
            for key in ("id", "store", "product", "price")
        }
        for offer in OFFERS
    ]


def get_offer_details(offer_id: str) -> dict[str, Any]:
    """Pobranie dostępności i kosztów dostawy."""

    print(f"  [FUNCTION] get_offer_details({offer_id})")

    offer = next(
        (item for item in OFFERS if item["id"] == offer_id),
        None
    )

    if offer is None:
        raise ValueError(f"Unknown offer: {offer_id}")

    return {
        "available": offer["available"],
        "shipping": offer["shipping"],
    }

class DemoState(TypedDict, total=False):
    goal: str

    candidates: list[dict[str, Any]]
    research_note: str

    verified_offers: list[dict[str, Any]]
    verification_note: str

    ranking: list[dict[str, Any]]
    final_answer: str

def researcher_node(state: DemoState) -> dict:

    print("\n[RESEARCHER] Searching for offers...")

    candidates = search_offers(state["goal"])

    note = ask_llm(
        system_prompt="""
        You are a research specialist.
        Summarize the search results briefly.
        Do not invent information.
        Do not select the best offer yet.
        """,
        user_prompt=f"""
        Goal:
        {state['goal']}

        Search results:
        {json.dumps(candidates, ensure_ascii=False, indent=2)}

        Summarize the results in Polish in 2 sentences.
        """,
    )

    print("  [LLM]", note)

    return {
        "candidates": candidates,
        "research_note": note,
    }

def verifier_node(state: DemoState) -> dict:

    print("\n[VERIFIER] Checking offers...")

    verified = []

    for candidate in state["candidates"]:

        details = get_offer_details(candidate["id"])

        verified.append({
            **candidate,
            **details,
        })

    note = ask_llm(
        system_prompt="""
        You are an offer verification specialist.
        Report availability and shipping costs.
        Do not calculate total prices.
        Do not select the winner.
        Use only the provided data.
        """,
        user_prompt=f"""
        Verified offers:
        {json.dumps(verified, ensure_ascii=False, indent=2)}

        Summarize the verification results in Polish.
        """,
    )

    print("  [LLM]", note)

    return {
        "verified_offers": verified,
        "verification_note": note,
    }

def analyst_node(state: DemoState) -> dict:

    print("\n[ANALYST] Comparing offers...")

    eligible = []

    for offer in state["verified_offers"]:

        if offer["available"] and offer["shipping"] is not None:

            eligible.append({
                **offer,
                "total_price": offer["price"] + offer["shipping"],
            })

    ranking = sorted(
        eligible,
        key=lambda offer: offer["total_price"]
    )

    if not ranking:
        final_answer = "Nie znaleziono dostępnej oferty."
    else:

        best = ranking[0]

        lines = [
            "Ranking dostępnych ofert (cena + dostawa):"
        ]

        for i, offer in enumerate(ranking, start=1):

            lines.append(
                f"{i}. {offer['store']}: "
                f"{offer['price']} + {offer['shipping']} "
                f"= {offer['total_price']} PLN"
            )

        lines.append(
            f"\nRekomendacja: {best['store']} "
            f"({best['total_price']} PLN)."
        )

        final_answer = "\n".join(lines)

    print(final_answer)

    return {
        "ranking": ranking,
        "final_answer": final_answer,
    }

builder = StateGraph(DemoState)

builder.add_node("researcher", researcher_node)
builder.add_node("verifier", verifier_node)
builder.add_node("analyst", analyst_node)

builder.add_edge(START, "researcher")
builder.add_edge("researcher", "verifier")
builder.add_edge("verifier", "analyst")
builder.add_edge("analyst", END)

workflow = builder.compile()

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

