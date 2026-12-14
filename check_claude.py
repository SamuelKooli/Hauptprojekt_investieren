"""Check backend credentials and model access without generating model answers."""

from importlib import import_module
import json
import os
import re
from urllib.parse import quote

from ai_provider import ClaudeProvider, safe_provider_error


def redacted_reason(error, secrets):
    """Show only the API's reason field, with credentials removed before printing."""
    body = getattr(error, "body", None)
    detail = body.get("error", {}) if isinstance(body, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    message = detail.get("message") or getattr(error, "api_message", None)
    if not isinstance(message, str):
        return None
    # Never use str(error): SDK exceptions can contain request headers and bodies.
    for secret in sorted({value for value in secrets if isinstance(value, str) and value}, key=len, reverse=True):
        for representation in {secret, quote(secret, safe=""), json.dumps(secret)[1:-1]}:
            message = message.replace(representation, "[REDACTED]")
    message = re.sub(r"\b(?:sk|sess|rk|pk)-[A-Za-z0-9._-]{8,}", "[REDACTED]", message)
    message = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [REDACTED]", message)
    message = re.sub(r"(?i)\b(x-api-key|authorization|api[_ -]?key)\s*[:=]\s*[^\r\n,;]+",
                     r"\1: [REDACTED]", message)
    message = " ".join("".join(character if character.isprintable() else " " for character in message).split())
    return message[:1000] or None


def print_failure(label, error, secrets):
    status = getattr(error, "status_code", None)
    prefix = f"HTTP {status}. " if isinstance(status, int) and 100 <= status <= 599 else ""
    print(label + ": " + prefix + str(safe_provider_error(error)))
    reason = redacted_reason(error, secrets)
    if reason:
        print("Provider reason (credentials redacted): " + reason)


def main():
    providers = [("Daily reports", ClaudeProvider(purpose="analysis")),
                 ("Chat", ClaudeProvider(purpose="chat"))]
    for _, provider in providers:
        status = provider.status()
        if not status["configured"]:
            print(status["message"])
            return 1

    print("Checking Claude model access. No model answers are generated.")
    print("Custom API endpoint: " + ("yes" if os.environ.get("ANTHROPIC_BASE_URL") else "no"))
    print("Custom API headers: " + ("yes" if os.environ.get("ANTHROPIC_CUSTOM_HEADERS") else "no"))
    secrets = [provider.api_key for _, provider in providers]
    client = None
    successful = True
    try:
        sdk = import_module("anthropic")
        client = sdk.Anthropic(api_key=providers[0][1].api_key, timeout=15, max_retries=0)
        # Include SDK authentication overrides in redaction, but never display headers.
        headers = getattr(client, "default_headers", {})
        if isinstance(headers, dict):
            for name, value in headers.items():
                if isinstance(name, str) and any(word in name.lower() for word in ("auth", "key", "token", "secret")):
                    if isinstance(value, str):
                        secrets.extend([value, value.removeprefix("Bearer ")])
        for label, provider in providers:
            try:
                client.models.retrieve(model_id=provider.model)
                print(label + ": model metadata is accessible.")
            except Exception as error:
                successful = False
                print_failure(label, error, secrets)
                if getattr(error, "status_code", None) == 404:
                    print("The configured model was not found or is unavailable to this account.")
                if getattr(error, "status_code", None) == 401:
                    break
    except Exception as error:
        print_failure("Connection", error, secrets)
        return 1
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    if successful:
        print("Credentials and model metadata access confirmed. Generation and billing were not tested.")
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
