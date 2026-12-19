"""Check that the configured Bedrock model is usable in the approved region.

    python -m app.scripts.bedrock_check            # lists what the region offers and checks BEDROCK_MODEL_ID
    python -m app.scripts.bedrock_check --invoke   # also makes one tiny tool call (a few tokens of cost)

Needs AWS credentials with bedrock:ListFoundationModels, bedrock:ListInferenceProfiles and
bedrock:InvokeModel. Run it from the environment the worker runs in. Exit code 0 means the model is available.
"""

import argparse
import sys
from typing import Any

from app.core.config import get_settings


def available_ids(bedrock: Any) -> tuple[set[str], set[str]]:
    profiles: set[str] = set()
    token = None
    while True:
        kwargs = {"nextToken": token} if token else {}
        page = bedrock.list_inference_profiles(**kwargs)
        profiles |= {p["inferenceProfileId"] for p in page.get("inferenceProfileSummaries", [])}
        token = page.get("nextToken")
        if not token:
            break
    models = {m["modelId"] for m in bedrock.list_foundation_models().get("modelSummaries", [])}
    return profiles, models


def check(region: str, model_id: str, bedrock: Any = None) -> dict[str, Any]:
    if bedrock is None:
        import boto3

        bedrock = boto3.client("bedrock", region_name=region)
    profiles, models = available_ids(bedrock)
    claude = sorted(i for i in profiles | models if "claude" in i.lower() or "nova" in i.lower())
    return {
        "region": region,
        "model_id": model_id,
        "available": model_id in profiles or model_id in models,
        "as": "inference profile" if model_id in profiles else "foundation model" if model_id in models else None,
        "tool_use_candidates": claude,
    }


def invoke(region: str, model_id: str, runtime: Any = None) -> str:
    if runtime is None:
        import boto3

        runtime = boto3.client("bedrock-runtime", region_name=region)
    tool = {"name": "record", "description": "Record the answer", "inputSchema": {"json": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}}}
    resp = runtime.converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"text": "Call the tool with ok=true."}]}],
        inferenceConfig={"maxTokens": 64, "temperature": 0.0},
        toolConfig={"tools": [{"toolSpec": tool}], "toolChoice": {"tool": {"name": "record"}}},
    )
    return resp.get("stopReason", "?")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--invoke", action="store_true", help="make one small tool call to prove access")
    args = parser.parse_args()
    s = get_settings()
    if not s.bedrock_region:
        print("BEDROCK_REGION is not set. Set it to the approved deployment region.")
        return 2
    report = check(s.bedrock_region, s.bedrock_model_id)
    print(f"Region {report['region']}: model '{report['model_id']}' is "
          f"{'available as a ' + report['as'] if report['available'] else 'NOT available'}.")
    if not report["available"]:
        print("Models and profiles in this region that suggest tool-use support:")
        for i in report["tool_use_candidates"]:
            print("  ", i)
        return 1
    if args.invoke:
        print("Test tool call stop reason:", invoke(s.bedrock_region, s.bedrock_model_id))
    return 0


if __name__ == "__main__":
    sys.exit(main())
