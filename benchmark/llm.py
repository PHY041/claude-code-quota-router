#!/usr/bin/env python3
"""Shared LLM callers for the benchmark.

Three independent model families are used so the benchmark is not circular:
  - GPT-5.4          (OpenAI)  -> candidate generation + annotator A
  - Gemini-2.5-Pro   (Google)  -> annotator B
  - Gemini-2.5-Flash (Google)  -> SYSTEM UNDER TEST (the router's judge)

Keys are read from environment variables ONLY:
  OPENAI_API_KEY, GOOGLE_GENAI_API_KEY
No keys are ever hardcoded.
"""
import os
import re
import json
import time
import urllib.request
import urllib.error


def get_key(var: str):
    return (os.environ.get(var) or "").strip() or None


OPENAI_KEY = get_key("OPENAI_API_KEY")
GOOGLE_KEY = get_key("GOOGLE_GENAI_API_KEY")


# --------------------------------------------------------------------------- #
# OpenAI GPT-5.4
# --------------------------------------------------------------------------- #
def gpt(system: str, user: str, *, temperature: float = 0.0, json_mode: bool = True,
        model: str = "gpt-5.4", retries: int = 4, timeout: int = 90) -> str:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    data = json.dumps(body).encode()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions", data=data,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {OPENAI_KEY}"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            return d["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read().decode()[:200]}"
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:200]}"
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"gpt failed after {retries}: {last}")


# --------------------------------------------------------------------------- #
# Google Gemini (google-direct generateContent)
# --------------------------------------------------------------------------- #
def gemini(system: str, user: str, *, model: str, schema: dict | None = None,
           temperature: float = 0.0, retries: int = 4, timeout: int = 90) -> str:
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent?key={GOOGLE_KEY}")
    gen = {"temperature": temperature}
    if schema is not None:
        gen["responseMimeType"] = "application/json"
        gen["responseSchema"] = schema
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": gen,
    }
    data = json.dumps(body).encode()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            return d["candidates"][0]["content"]["parts"][0]["text"]
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read().decode()[:200]}"
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:200]}"
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"gemini({model}) failed after {retries}: {last}")


def loads_lenient(txt: str):
    """Parse JSON that may be wrapped in ```json fences or have leading prose."""
    txt = txt.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z]*\n?", "", txt)
        txt = re.sub(r"\n?```$", "", txt).strip()
    try:
        return json.loads(txt)
    except Exception:
        m = re.search(r"[\{\[].*[\}\]]", txt, re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise


if __name__ == "__main__":
    print("OPENAI key:", bool(OPENAI_KEY), "| GOOGLE key:", bool(GOOGLE_KEY))
    print("gpt:", gpt("Reply JSON.", 'Return {"ok":true}'))
    print("flash:", gemini("Reply JSON.", 'Return {"ok":true}', model="gemini-2.5-flash",
                           schema={"type": "object", "properties": {"ok": {"type": "boolean"}},
                                   "required": ["ok"]}))
    print("pro:", gemini("Reply JSON.", 'Return {"ok":true}', model="gemini-2.5-pro",
                         schema={"type": "object", "properties": {"ok": {"type": "boolean"}},
                                 "required": ["ok"]}))
