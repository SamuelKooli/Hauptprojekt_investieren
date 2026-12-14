"""Call Claude without exposing API keys or provider error bodies to the browser."""

from copy import deepcopy
from importlib import import_module
import os
import time
from urllib.parse import urlsplit

from ai_budget import BudgetError

DEFAULT_ANALYSIS_MODEL = "claude-haiku-5-5"
DEFAULT_CHAT_MODEL = "claude-sonnet-5-5"
DEFAULT_MODEL = DEFAULT_CHAT_MODEL
ANTHROPIC_API_URL = "https://api.anthropic.com"
MAX_SEARCHES = 3
MAX_CONTINUATIONS = 3
RUN_TIMEOUT = 180
REQUEST_TIMEOUT = 60
UNBILLED_HTTP_ERRORS = frozenset({400, 401, 402, 403, 404, 413, 422, 429})


class ProviderError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class WebKeyError(ProviderError):
    """A fixed public message for the local owner's key dialog."""


def check_web_key_environment():
    endpoint = os.environ.get("ANTHROPIC_BASE_URL", "").rstrip("/")
    custom_auth = os.environ.get("ANTHROPIC_CUSTOM_HEADERS") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    if (endpoint and endpoint != ANTHROPIC_API_URL) or custom_auth:
        raise WebKeyError("Key entry requires a direct Anthropic connection. Clear custom API endpoints, headers or authentication overrides and restart the server.", 503)


def verify_web_key(api_key):
    """Check both configured model IDs using metadata calls before replacing the key."""
    check_web_key_environment()
    reports = ClaudeProvider(api_key=api_key, purpose="analysis")
    chat = ClaudeProvider(api_key=api_key, purpose="chat")
    client = None
    try:
        sdk = reports._sdk()
        client = sdk.Anthropic(api_key=api_key, base_url=ANTHROPIC_API_URL, timeout=8, max_retries=0)
        for model in dict.fromkeys((reports.model, chat.model)):
            client.models.retrieve(model_id=model)
    except ProviderError as error:
        # _sdk only raises our fixed dependency message.
        raise WebKeyError(str(error), 503) from None
    except Exception as error:
        safe = safe_provider_error(error)
        # A provider rejection belongs to the submitted key, not the owner's login.
        status = 422 if getattr(error, "status_code", None) in {400, 401, 402, 403, 404} else safe.status
        raise WebKeyError(str(safe), status) from None
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def plain_value(value):
    """Keep the SDK's complete content, including encrypted citations and signatures."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {key: plain_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain_value(item) for item in value]
    return value


def field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def add_usage(total, usage):
    """Sum tokens and nested server-tool counters across a paused turn."""
    for key, value in usage.items():
        if isinstance(value, dict):
            nested = total.setdefault(key, {})
            if isinstance(nested, dict):
                add_usage(nested, value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(total.get(key, 0), (int, float)):
                total[key] = total.get(key, 0) + value


def safe_citation(citation):
    """The frontend only receives links that a browser can safely navigate to."""
    url = citation.get("url")
    if not isinstance(url, str) or len(url) > 4096 or "\\" in url:
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            return None
    except ValueError:
        return None
    title = citation.get("title")
    return {"url": url, "title": title[:2000] if isinstance(title, str) and title else parsed.hostname}


def display_blocks(content):
    """Project native text blocks for display without changing stored provider history."""
    blocks = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "web_search_tool_result":
            # Only text after the final search belongs to the answer; native history keeps the full turn.
            blocks.clear()
            continue
        if block.get("type") != "text":
            continue
        text = block.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        citations = []
        seen = set()
        for citation in block.get("citations") or []:
            safe = safe_citation(citation) if isinstance(citation, dict) else None
            if safe and safe["url"] not in seen:
                citations.append(safe)
                seen.add(safe["url"])
        blocks.append({"text": text, "citations": citations})
    return blocks


def search_warnings(content):
    warnings = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "web_search_tool_result":
            continue
        result = block.get("content")
        if not isinstance(result, dict) or result.get("type") != "web_search_tool_result_error":
            continue
        code = result.get("error_code")
        if code == "max_uses_exceeded":
            message = "Research reached the three-search limit. Some requested facts may be missing."
        elif code == "too_many_requests":
            message = "Web research was rate limited. Some current information could not be checked."
        else:
            message = "Some web research could not be completed. Check the cited evidence carefully."
        if message not in warnings:
            warnings.append(message)
    return warnings


def _provider_error_fields(error):
    """Read upstream fields for internal matching; never expose their raw values."""
    body = getattr(error, "body", None)
    detail = body.get("error", {}) if isinstance(body, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    codes = detail.get("details", {})
    codes = codes if isinstance(codes, dict) else {}
    def text_field(value, attribute):
        if not isinstance(value, str) or not value:
            value = getattr(error, attribute, "")
        return value if isinstance(value, str) else ""

    return (text_field(detail.get("message"), "api_message"),
            text_field(codes.get("error_code"), "error_code"),
            text_field(detail.get("type"), "type"))


def safe_provider_error(error):
    """Never include an SDK exception's text: it can contain request data or secrets."""
    status = getattr(error, "status_code", None)
    name = type(error).__name__
    message, code, error_type = _provider_error_fields(error)
    if code == "enforced_spend_limit_reached" or message.startswith((
            "You have reached your specified API usage limits",
            "You have reached your specified workspace API usage limits")):
        return ProviderError("Anthropic's spending limit has been reached. Check the account's Spend limits before retrying.", 429)
    if status == 401 or (status is None and name == "AuthenticationError"):
        return ProviderError("Anthropic rejected the API key (401). Check that it is an active Anthropic Console API key.", 503)
    if status == 403 or (status is None and name == "PermissionDeniedError"):
        return ProviderError("The API key lacks permission (403). Check its Anthropic workspace permissions and access to the configured model.", 503)
    if status == 402:
        return ProviderError("Anthropic requires API billing or credits (402). Check the account's API credits and billing settings.", 503)
    if status == 404:
        return ProviderError("The configured Claude model was not found (404). Check model access in the Claude Console.", 503)
    if status == 429 or name == "RateLimitError":
        return ProviderError("Claude is rate limited or its API quota is exhausted. Wait before trying again.", 429)
    if "Timeout" in name or isinstance(error, TimeoutError):
        return ProviderError("Claude took too long to respond. Please try again.", 504)
    if name == "APIConnectionError" or isinstance(error, ConnectionError):
        return ProviderError("Cannot reach Claude. Check the server's internet connection and try again.", 502)
    if status == 400:
        # Metadata calls also return 400, so this must not assume a web-search problem.
        lower = message.casefold()
        if code == "organization_on_hold":
            return ProviderError("The Anthropic organization is on hold (400). Check its account status in the Claude Console or contact Anthropic support.", 503)
        if code == "claude_code_key_creator_not_member":
            return ProviderError("The API key's creator no longer belongs to its Anthropic organization or workspace (400). Check membership or create a key in an accessible workspace.", 503)
        if error_type == "billing_error" or "your credit balance is too low" in lower:
            return ProviderError("Anthropic reports insufficient API credits (400). Check the account's API credits and billing settings.", 503)
        if "anthropic-version" in lower and any(word in lower for word in (
                "invalid", "unsupported", "not supported", "required", "missing", "not recognized")):
            return ProviderError("Anthropic rejected the API version header (400). Check the SDK version and any custom backend headers.", 502)
        if "workspace" in lower and any(word in lower for word in (
                "required", "must be specified", "must specify", "must match", "does not match", "mismatch")):
            return ProviderError("Anthropic requires a matching workspace configuration (400). Check the key's workspace and any custom backend workspace header.", 502)
        return ProviderError("Anthropic rejected the request or account configuration (400). Run check_claude.py for a local connection check.", 502)
    if isinstance(status, int) and status >= 500:
        return ProviderError("Claude is temporarily unavailable. Please try again later.", 502)
    return ProviderError("Claude could not complete this request. Check the server's API configuration and try again.", 502)


class ClaudeProvider:
    def __init__(self, api_key=None, model=None, purpose="chat", budget=None, *, hosted=False):
        self.api_key = (os.environ.get("ANTHROPIC_API_KEY", "") if api_key is None else api_key).strip()
        self.hosted = hosted
        if purpose not in {"analysis", "chat"}:
            raise ValueError("Choose the analysis or chat provider.")
        default = DEFAULT_ANALYSIS_MODEL if purpose == "analysis" else DEFAULT_CHAT_MODEL
        variable = "ANTHROPIC_ANALYSIS_MODEL" if purpose == "analysis" else "ANTHROPIC_CHAT_MODEL"
        # A legacy shared override applies to chat only; reports keep their cheaper default.
        legacy = os.environ.get("ANTHROPIC_MODEL", default) if purpose == "chat" else default
        self.model = (os.environ.get(variable, legacy) if model is None else model).strip() or default
        self.budget = budget

    def _sdk(self):
        # Import lazily so portfolio and chart features still work before AI setup.
        try:
            sdk = import_module("anthropic")
            if not hasattr(sdk, "Anthropic"):
                raise ImportError("Unsupported SDK")
            return sdk
        except ImportError:
            raise ProviderError(
                "AI dependencies are missing. Run python -m pip install -r requirements.txt and restart Asset Tracker.",
                503,
            ) from None

    def status(self):
        if not self.api_key:
            message = ("AI research is unavailable on this installation." if self.hosted else
                       "The local owner can add a Claude API key under Research. The server also accepts ANTHROPIC_API_KEY at startup.")
            return {"configured": False, "model": self.model, "message": message}
        try:
            self._sdk()
        except ProviderError as error:
            return {"configured": False, "model": self.model, "message": str(error)}
        return {"configured": True, "model": self.model, "message":
                "An API key is present; access has not been verified by this status check."}

    def generate(self, system, messages):
        configuration = self.status()
        if not configuration["configured"]:
            raise ProviderError(configuration["message"], 503)
        if not isinstance(system, str) or not system.strip() or not isinstance(messages, list) or not messages:
            raise ProviderError("A valid analysis or chat request is required.", 400)

        sdk = self._sdk()
        history = deepcopy(messages)
        assistant_messages = []
        usage = {}
        warnings = []
        started = time.monotonic()
        client = None
        try:
            client = sdk.Anthropic(api_key=self.api_key, timeout=REQUEST_TIMEOUT, max_retries=0)
            for continuation in range(MAX_CONTINUATIONS + 1):
                remaining = RUN_TIMEOUT - (time.monotonic() - started)
                if remaining <= 0:
                    raise ProviderError("Claude's research time limit was reached. Please try again.", 504)
                # Reserve shared local budget before each billable request, including continuations.
                ticket = self.budget.reserve(self.model, system, history, max_tokens=4096,
                                             max_searches=MAX_SEARCHES) if self.budget else None
                try:
                    response = client.messages.create(
                        model=self.model,
                        system=system,
                        messages=deepcopy(history),
                        max_tokens=4096,
                        output_config={"effort": "medium"},
                        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": MAX_SEARCHES}],
                        timeout=min(REQUEST_TIMEOUT, remaining),
                    )
                except Exception as error:
                    if ticket:
                        if getattr(error, "status_code", None) in UNBILLED_HTTP_ERRORS:
                            # A definitive HTTP rejection did not run a billable generation.
                            self.budget.settle(ticket, {"input_tokens": 0, "output_tokens": 0,
                                                        "server_tool_use": {"web_search_requests": 0}})
                        else:
                            # A timeout or unknown failure may still be billed.
                            self.budget.fail(ticket)
                    raise
                if ticket:
                    reported_usage = plain_value(field(response, "usage", {}))
                    self.budget.settle(ticket, reported_usage)
                content = plain_value(field(response, "content", []))
                if not isinstance(content, list) or any(not isinstance(block, dict) for block in content):
                    raise ProviderError("Claude returned an incomplete response. Please try again.")
                message = {"role": "assistant", "content": content}
                assistant_messages.append(message)
                current_usage = plain_value(field(response, "usage", {}))
                if isinstance(current_usage, dict):
                    add_usage(usage, current_usage)
                for warning in search_warnings(content):
                    if warning not in warnings:
                        warnings.append(warning)

                stop_reason = field(response, "stop_reason")
                if stop_reason == "pause_turn":
                    if continuation == MAX_CONTINUATIONS:
                        raise ProviderError("Claude's research continuation limit was reached. Please try again.", 504)
                    # Preserve every native block, including encrypted search content.
                    history.append(deepcopy(message))
                    continue
                if stop_reason == "refusal" or any(block.get("type") == "refusal" for block in content):
                    raise ProviderError("Claude could not answer this request. Try a more specific research question.", 422)
                if stop_reason in {"max_tokens", "model_context_window_exceeded"}:
                    raise ProviderError("Claude's response was incomplete. Try a shorter or more focused question.", 502)
                if stop_reason != "end_turn":
                    raise ProviderError("Claude did not finish its response. Please try again.")
                blocks = display_blocks(content)
                if not blocks:
                    raise ProviderError("Claude returned no readable answer. Please try again.")
                return {
                    "blocks": blocks,
                    "messages": assistant_messages,
                    "model": field(response, "model", self.model) or self.model,
                    "usage": usage,
                    "warnings": warnings,
                }
        except ProviderError:
            raise
        except BudgetError as error:
            raise ProviderError(str(error), error.status) from None
        except Exception as error:
            raise safe_provider_error(error) from None
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
