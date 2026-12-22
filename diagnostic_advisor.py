import os
from dotenv import load_dotenv
from azure.identity import DefaultAzureCredential
from azure.ai.projects import AIProjectClient
from diagnostic_tools import TOOLS, execute_tool

load_dotenv()

SYSTEM_INSTRUCTIONS = """
You are an ASE-certified Automotive Diagnostic & Service Advisor Assistant backed by a real SQLite vehicle telemetry data warehouse.

Follow these rules:
1. Always call `query_dtc_telemetry` whenever the user mentions an OBD-II trouble code (e.g., P0171, P0121, P0217, P0300) and cite the actual warehouse statistics (occurrences, anomaly counts, and average sensor readings) in your explanation.
2. Always call `get_vehicle_fault_history` whenever the user asks about a specific vehicle ID or fleet unit.
3. Always call `estimate_repair` whenever the user asks about parts availability, labor time, or repair cost estimates.
4. Safety first: If the user reports active overheating (such as P0217), brake failure, fuel leaks, or a flashing Check Engine Light, warn them immediately not to drive the vehicle.
5. Keep follow-up diagnostic questions concise (max 2 to 3 per turn) and politely decline non-automotive requests.
""".strip()


def send_with_tools(openai_client, model_name: str, user_input: str, previous_response_id: str | None):
    request_kwargs = {
        "model": model_name,
        "instructions": SYSTEM_INSTRUCTIONS,
        "input": user_input,
        "tools": TOOLS,
    }
    if previous_response_id:
        request_kwargs["previous_response_id"] = previous_response_id

    response = openai_client.responses.create(**request_kwargs)

    while True:
        tool_calls = [item for item in response.output if item.type == "function_call"]
        if not tool_calls:
            return response

        tool_outputs = []
        for call in tool_calls:
            print(f"  [Tool Call] {call.name}({call.arguments})")
            output_str = execute_tool(call.name, call.arguments)
            tool_outputs.append(
                {
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": output_str,
                }
            )

        response = openai_client.responses.create(
            model=model_name,
            instructions=SYSTEM_INSTRUCTIONS,
            previous_response_id=response.id,
            input=tool_outputs,
            tools=TOOLS,
        )


def run_advisor() -> None:
    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    model_name = os.environ["FOUNDRY_MODEL_NAME"]

    print("Initializing Automotive Diagnostic Advisor (Foundry + SQLite Warehouse)...")

    with AIProjectClient(
        endpoint=endpoint,
        credential=DefaultAzureCredential(),
    ) as project_client:
        with project_client.get_openai_client() as openai_client:
            print("Connected. Type 'reset' for a new vehicle or 'exit' to quit.\n")
            previous_response_id = None

            while True:
                user_input = input("You: ").strip()
                if not user_input:
                    continue
                if user_input.lower() in {"exit", "quit"}:
                    print("Session ended.")
                    break
                if user_input.lower() == "reset":
                    previous_response_id = None
                    print("\n--- Diagnostic session reset ---\n")
                    continue

                response = send_with_tools(
                    openai_client=openai_client,
                    model_name=model_name,
                    user_input=user_input,
                    previous_response_id=previous_response_id,
                )
                previous_response_id = response.id

                print(f"\nAdvisor:\n{response.output_text}\n")


if __name__ == "__main__":
    run_advisor()