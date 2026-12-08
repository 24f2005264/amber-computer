"""Quick preflight: is the API key set and does the model answer? Run: python check_setup.py"""
import os
import sys

import anthropic

from amber import config, llm

if not os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_API_KEY", "").endswith("..."):
    sys.exit("✗ ANTHROPIC_API_KEY is missing. Put it in the .env file next to app.py.")

try:
    r = llm.create(max_tokens=200, messages=[{"role": "user", "content": "Reply with exactly: Amber online"}],
                   output_config={"effort": "low"})
    text = " ".join(b.text for b in r.content if b.type == "text")
    print(f"✓ Connected to {config.MODEL}: {text.strip()}")
except anthropic.AuthenticationError:
    sys.exit("✗ The API key was rejected. Check that it was copied fully into .env.")
except anthropic.PermissionDeniedError as e:
    sys.exit(f"✗ The key has no access to {config.MODEL}: {e}")
except anthropic.RateLimitError:
    sys.exit("✗ Rate limited or out of credits. Check your Anthropic Console billing.")
except anthropic.APIConnectionError:
    sys.exit("✗ Could not reach the API. Check your internet connection.")
