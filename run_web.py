"""Convenience entry point to start the FastAPI web dashboard."""

import argparse
import os

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the AI Personal Assistant web UI")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port (default: 8000)")
    parser.add_argument("--provider", help="Override LLM_PROVIDER (gemini | openai | ollama | demo)")
    parser.add_argument("--model", help="Override LLM_MODEL")
    args = parser.parse_args()

    if args.provider:
        os.environ["LLM_PROVIDER"] = args.provider
    if args.model:
        os.environ["LLM_MODEL"] = args.model

    uvicorn.run("assistant.web:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
