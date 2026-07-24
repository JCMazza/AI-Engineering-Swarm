"""
Probe which Anthropic Claude models are available in your Vertex AI project.
Usage: python probe_models.py --project YOUR_PROJECT --location us-east5
"""
import argparse
from langchain_core.messages import HumanMessage
from langchain_google_vertexai.model_garden import ChatAnthropicVertex

CANDIDATES = [
    "claude-opus-4-8",
    "claude-opus-4-7",
    "claude-opus-4-5",
    "claude-sonnet-4-6",
    "claude-sonnet-4-5",
    "claude-haiku-4-5",
    "claude-3-5-sonnet",
    "claude-3-5-haiku",
]

LOCATIONS = ["us-central1", "global", "us-east5", "europe-west1"]

def probe(project: str, location: str) -> None:
    targets = LOCATIONS if location == "auto" else [location]
    for loc in targets:
        print(f"\nProbing project={project}  location={loc}\n")
        available = []
        for model_id in CANDIDATES:
            try:
                llm = ChatAnthropicVertex(
                    model_name=model_id,
                    project=project,
                    location=loc,
                    max_tokens=10,
                )
                llm.invoke([HumanMessage(content="Hi")])
                print(f"  ✓  {model_id}")
                available.append(model_id)
            except Exception as e:
                short = str(e)[:100].replace("\n", " ")
                print(f"  ✗  {model_id}  →  {short}")

        if available:
            print(f"\n  Available in {loc}: {available}")
            return  # stop at first working location

    print("\nNo models found in any location — check Model Garden access in GCP console")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--location", default="us-east5")
    args = parser.parse_args()
    probe(args.project, args.location)
