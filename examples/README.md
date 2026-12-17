# Course demos

Reference patterns the bootstrap builds on (run against LM Studio, see `.env.example`):

| Demo | Pattern | Used in the tutor |
|---|---|---|
| `demo_a_sequential.py` | fixed pipeline of LLM nodes, deterministic decision in code | LLM for content, code for decisions |
| `demo_b_retry_loop.py` | `create_agent` with tools, conditional edge looping back with a round limit | supplement cycle with attempt counter, Tutor loops |
| `demo_c_parallel_fanout.py` | `Send` fan-out / fan-in with an `operator.add` reducer | `transcript` reducer; candidate for parallel gap coverage checks |

`uv run python examples/demo_a_sequential.py`
