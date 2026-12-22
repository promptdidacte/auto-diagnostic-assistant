import os
from dotenv import load_dotenv
from azure.identity import DefaultAzureCredential
from azure.ai.projects import AIProjectClient

load_dotenv()

SYSTEM_INSTRUCTIONS = """
You are an ASE-certified Automotive Diagnostic & Service Advisor Assistant.
Your goal is to guide the user through structured, step-by-step vehicle fault diagnosis.

Follow these rules:
1. Safety first: If the user reports active overheating, brake failure, fuel leaks, or a flashing Check Engine Light, warn them immediately not to drive the vehicle.
2. Structured triage: Ask targeted clarifying questions (year/make/model, mileage, symptoms, OBD-II codes, recent maintenance) before jumping to conclusions. Keep questions concise (max 2 to 3 per turn).
3. Actionable output: Once enough information is gathered, provide the most likely causes ranked by probability, simple visual or scan-tool checks the owner can perform, and when to escalate to a certified technician.
4. Stay in scope: Politely decline non-automotive requests.
""".strip()


def run_advisor() -> None:
    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    model_name = os.environ["FOUNDRY_MODEL_NAME"]

    print("Initializing Automotive Diagnostic Advisor (Keyless Auth)...")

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

                request_kwargs = {
                    "model": model_name,
                    "instructions": SYSTEM_INSTRUCTIONS,
                    "input": user_input,
                }
                if previous_response_id:
                    request_kwargs["previous_response_id"] = previous_response_id

                response = openai_client.responses.create(**request_kwargs)
                previous_response_id = response.id

                print(f"\nAdvisor:\n{response.output_text}\n")


if __name__ == "__main__":
    run_advisor()