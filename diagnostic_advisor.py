import json
import os
import time
from datetime import datetime, timezone
from dotenv import load_dotenv
from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential
from azure.ai.projects import AIProjectClient
from openai import BadRequestError, OpenAIError
from diagnostic_tools import TOOLS, execute_tool

load_dotenv()

LOG_FILE = "session_telemetry.jsonl"

SYSTEM_INSTRUCTIONS = """
You are an ASE-certified Automotive Diagnostic & Service Advisor Assistant backed by a real SQLite vehicle telemetry data warehouse.

Follow these rules:
1. Always call `query_dtc_telemetry` whenever the user mentions an OBD-II trouble code (e.g., P0171, P0121, P0217, P0300) and cite the actual warehouse statistics (occurrences, anomaly counts, and average sensor readings) in your explanation.
2. Always call `get_vehicle_fault_history` whenever the user asks about a specific vehicle ID or fleet unit.
3. Always call `estimate_repair` whenever the user asks about parts availability, labor time, or repair cost estimates.
4. Safety first: If the user reports active overheating (such as P0217), brake failure, fuel leaks, or a flashing Check Engine Light, warn them immediately not to drive the vehicle.
5. Keep follow-up diagnostic questions concise (max 2 to 3 per turn) and politely decline non-automotive requests.
""".strip()


def is_content_filter_error(err: Exception) -> bool:
    """Return True if an exception was triggered by Foundry guardrails or Prompt Shields."""
    code = str(getattr(err, "code", "") or "").lower()
    message = str(err).lower()
    markers = ("content_filter", "jailbreak", "prompt_shield", "responsible")
    return any(marker in code or marker in message for marker in markers)


def log_turn_metrics(
    model_name: str,
    response_id: str | None,
    latency_ms: float,
    ttft_ms: float | None,
    tool_names: list[str],
    usage,
    status: str = "completed",
    error_code: str | None = None,
) -> None:
    record = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model": model_name,
        "status": status,
        "error_code": error_code,
        "response_id": response_id,
        "ttft_ms": round(ttft_ms, 1) if ttft_ms is not None else None,
        "latency_ms": round(latency_ms, 1),
        "tools_called": tool_names,
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
        "total_tokens": getattr(usage, "total_tokens", None),
    }
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def _stream_single_turn(openai_client, request_kwargs: dict, start_time: float):
    """Stream one Responses API call, printing text deltas as they arrive."""
    stream = openai_client.responses.create(**request_kwargs, stream=True)
    final_response = None
    printed_header = False
    ttft_ms = None

    for event in stream:
        if event.type == "response.output_text.delta":
            if not printed_header:
                ttft_ms = (time.perf_counter() - start_time) * 1000
                print("\nAdvisor:\n", end="", flush=True)
                printed_header = True
            print(event.delta, end="", flush=True)
        elif event.type in {"response.completed", "response.incomplete"}:
            final_response = event.response

    if printed_header:
        print()  # Finish the streamed line cleanly

    return final_response, ttft_ms


def send_with_tools(
    openai_client,
    model_name: str,
    user_input: str,
    previous_response_id: str | None,
):
    start_time = time.perf_counter()
    tools_called: list[str] = []
    first_ttft_ms = None

    request_kwargs = {
        "model": model_name,
        "instructions": SYSTEM_INSTRUCTIONS,
        "input": user_input,
        "tools": TOOLS,
    }
    if previous_response_id:
        request_kwargs["previous_response_id"] = previous_response_id

    try:
        response, ttft_ms = _stream_single_turn(openai_client, request_kwargs, start_time)
        if ttft_ms is not None:
            first_ttft_ms = ttft_ms

        while True:
            if response is None or getattr(response, "status", None) == "incomplete":
                latency_ms = (time.perf_counter() - start_time) * 1000
                print("\n[Safety Guardrail] Response was truncated or blocked by Microsoft Foundry content safety policies.")
                log_turn_metrics(
                    model_name=model_name,
                    response_id=getattr(response, "id", None),
                    latency_ms=latency_ms,
                    ttft_ms=first_ttft_ms,
                    tool_names=tools_called,
                    usage=getattr(response, "usage", None),
                    status="content_filtered",
                    error_code="incomplete_output_filter",
                )
                return None, latency_ms, first_ttft_ms

            tool_calls = [item for item in response.output if item.type == "function_call"]
            if not tool_calls:
                latency_ms = (time.perf_counter() - start_time) * 1000
                log_turn_metrics(
                    model_name=model_name,
                    response_id=response.id,
                    latency_ms=latency_ms,
                    ttft_ms=first_ttft_ms,
                    tool_names=tools_called,
                    usage=getattr(response, "usage", None),
                    status="completed",
                )
                return response, latency_ms, first_ttft_ms

            tool_outputs = []
            for call in tool_calls:
                tools_called.append(call.name)
                print(f"  [Tool Call] {call.name}({call.arguments})")
                output_str = execute_tool(call.name, call.arguments)
                tool_outputs.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.call_id,
                        "output": output_str,
                    }
                )

            follow_up_kwargs = {
                "model": model_name,
                "instructions": SYSTEM_INSTRUCTIONS,
                "previous_response_id": response.id,
                "input": tool_outputs,
                "tools": TOOLS,
            }
            response, ttft_ms = _stream_single_turn(openai_client, follow_up_kwargs, start_time)
            if first_ttft_ms is None and ttft_ms is not None:
                first_ttft_ms = ttft_ms

    except BadRequestError as err:
        if is_content_filter_error(err):
            latency_ms = (time.perf_counter() - start_time) * 1000
            print("\n[Safety Guardrail] This request was blocked by Microsoft Foundry Prompt Shields or content filters.")
            log_turn_metrics(
                model_name=model_name,
                response_id=None,
                latency_ms=latency_ms,
                ttft_ms=first_ttft_ms,
                tool_names=tools_called,
                usage=None,
                status="content_filtered",
                error_code=getattr(err, "code", "content_filter"),
            )
            return None, latency_ms, first_ttft_ms
        raise


def run_advisor() -> None:
    endpoint = os.getenv("FOUNDRY_PROJECT_ENDPOINT")
    model_name = os.getenv("FOUNDRY_MODEL_NAME")
    if not endpoint or not model_name:
        print("Configuration error: Set FOUNDRY_PROJECT_ENDPOINT and FOUNDRY_MODEL_NAME in .env.")
        return

    print("Initializing Automotive Diagnostic Advisor (Foundry Streaming + SQLite Warehouse)...")

    try:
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

                    try:
                        response, latency_ms, ttft_ms = send_with_tools(
                            openai_client=openai_client,
                            model_name=model_name,
                            user_input=user_input,
                            previous_response_id=previous_response_id,
                        )
                        if response is None:
                            print(f"\n  [Metrics] Status: content_filtered | Total: {latency_ms:.0f} ms\n")
                            continue

                        previous_response_id = response.id
                        usage = getattr(response, "usage", None)
                        total_tokens = getattr(usage, "total_tokens", "N/A")
                        ttft_str = f"{ttft_ms:.0f} ms" if ttft_ms is not None else "N/A"

                        print(f"\n  [Metrics] TTFT: {ttft_str} | Total: {latency_ms:.0f} ms | Tokens: {total_tokens}\n")
                    except (OpenAIError, AzureError) as api_err:
                        print(f"\n[API Error] Request failed: {api_err}\n")
    except AzureError as auth_err:
        print(f"Authentication or connection failed. Verify `az login` and RBAC roles. Details: {auth_err}")


if __name__ == "__main__":
    run_advisor()