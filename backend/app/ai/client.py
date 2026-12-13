# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Minimal client for OpenAI's Chat Completions API and compatible endpoints (Azure OpenAI
proxies, OpenRouter, Ollama, LM Studio, vLLM ...). Each user supplies their own key in Settings."""
import json
import re
import urllib.error
import urllib.request
from ..config import AI_API_KEY, AI_MODEL, AI_BASE_URL
from ..security import decrypt_secret
from ..storage import db, get_setting, iso


class AIError(Exception):
    pass


def config():
    """Active AI settings, or None when AI is off or no key is configured."""
    if not get_setting("ai_enabled", bool(AI_API_KEY)):
        return None
    enc = get_setting("ai_api_key_enc")
    key = decrypt_secret(enc) if enc else AI_API_KEY
    base = (get_setting("ai_base_url") or AI_BASE_URL).rstrip("/")
    if not key and not base.startswith(("http://localhost", "http://127.", "http://host.docker.internal", "http://ollama")):
        return None
    return {"api_key": key, "model": get_setting("ai_model") or AI_MODEL, "base_url": base,
            "send_query_text": get_setting("ai_send_query_text", True)}


def _log(kind, model, usage, ok, error=None):
    with db() as c:
        c.execute("INSERT INTO ai_calls(created_at,kind,model,prompt_tokens,completion_tokens,ok,error) VALUES(?,?,?,?,?,?,?)",
                  (iso(), kind, model, (usage or {}).get("prompt_tokens"), (usage or {}).get("completion_tokens"),
                   1 if ok else 0, (error or "")[:500] or None))


def _post(cfg, body, timeout):
    req = urllib.request.Request(cfg["base_url"] + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {})},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:600]
        try:
            detail = json.loads(detail).get("error", {}).get("message", detail)
        except Exception:
            pass
        raise AIError(f"AI provider returned HTTP {e.code}: {detail}")
    except urllib.error.URLError as e:
        raise AIError(f"Could not reach the AI provider at {cfg['base_url']}: {e.reason}")
    except (TimeoutError, OSError, ValueError, RuntimeError) as e:
        raise AIError(f"AI request to {cfg['base_url']} failed: {e}")


def chat_json(kind, system, user, cfg=None, timeout=180, temperature=None):
    """Send one request that must answer with a JSON object; returns the parsed object.
    temperature (e.g. 0 for repeatable reviews) is dropped for models that don't accept it."""
    cfg = cfg or config()
    if not cfg:
        raise AIError("AI is not configured. Add an API key in Settings.")
    body = {"model": cfg["model"], "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"}}
    if temperature is not None:
        body["temperature"] = temperature
    try:
        data = None
        for _ in range(3):
            try:
                data = _post(cfg, body, timeout)
                break
            except AIError as e:
                msg = str(e)
                if "response_format" in msg and "response_format" in body:
                    body.pop("response_format")  # provider without JSON mode
                elif "temperature" in msg and "temperature" in body:
                    body.pop("temperature")  # reasoning models accept only their default
                else:
                    raise
        if data is None:
            data = _post(cfg, body, timeout)
        content = data["choices"][0]["message"]["content"] or ""
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
        result = json.loads(content)
        _log(kind, cfg["model"], data.get("usage"), True)
        return result
    except AIError as e:
        _log(kind, cfg["model"], None, False, str(e))
        raise
    except (KeyError, IndexError, json.JSONDecodeError) as e:
        _log(kind, cfg["model"], None, False, f"bad response: {e}")
        raise AIError("The AI response was not valid JSON. Try again or choose a stronger model.")


def test_connection(cfg):
    r = chat_json("test", "Reply with a JSON object.", 'Return {"ok": true}.', cfg, timeout=30)
    return bool(r.get("ok"))
