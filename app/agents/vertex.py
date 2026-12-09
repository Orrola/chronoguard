"""Google Gen AI SDK adapter using Vertex AI Application Default Credentials."""

import json
import os
import re
from copy import copy
from time import monotonic

import google.auth
from google.auth.exceptions import DefaultCredentialsError, RefreshError, TransportError
from google import genai
from google.genai import errors, types

from app.agents.runtime import ModelCall, ModelError, ModelTurn


DEFAULT_MODEL = "gemini-3.5-flash"


def _provider_error(error) -> ModelError:
    if isinstance(error, DefaultCredentialsError):
        return ModelError("Vertex AI Application Default Credentials could not be loaded.")
    if isinstance(error, RefreshError):
        codes = ("invalid_rapt", "invalid_grant", "invalid_client", "unauthorized_client", "access_denied")
        code = next((code for code in codes if code in str(error)), None)
        return ModelError(f"Vertex AI ADC token refresh failed ({code})." if code else "Vertex AI ADC token refresh failed.")
    if isinstance(error, errors.APIError):
        code = error.code if type(error.code) is int else "unknown"
        status = error.status if isinstance(error.status, str) and re.fullmatch(r"[A-Z_]{3,40}", error.status) else None
        reasons = {401: "Authentication rejected", 403: "Permission or service access denied",
                   404: "Publisher model or endpoint unavailable", 429: "Quota or capacity exhausted"}
        reason = reasons.get(code, "Request rejected by the provider")
        return ModelError(f"Vertex AI HTTP {code}{f' {status}' if status else ''}. {reason}.", retryable=code in (502, 503, 504),
                          category="provider_timeout" if code == 504 or status == "DEADLINE_EXCEEDED" else "provider_error")
    if isinstance(error, TimeoutError) or type(error).__name__ in ("ReadTimeout", "ConnectTimeout", "WriteTimeout", "PoolTimeout"):
        return ModelError("Vertex AI request timed out.", category="provider_timeout")
    return ModelError(f"Vertex AI request failed ({type(error).__name__}).")


class VertexBackend:
    def __init__(self, model: str | None = None, project: str | None = None, location: str | None = None):
        self.model = model or os.environ.get("VERTEX_MODEL") or DEFAULT_MODEL
        self.project = project or os.environ.get("GOOGLE_CLOUD_PROJECT")
        self.location = location or os.environ.get("GOOGLE_CLOUD_LOCATION") or "global"
        self.deadline = None
        self.output_tokens = 2048
        self.thinking_level = None

    def with_deadline(self, deadline):
        backend = copy(self)
        backend.deadline = deadline
        return backend

    def with_generation_limits(self, output_tokens, thinking_level):
        backend = copy(self)
        backend.output_tokens = output_tokens
        backend.thinking_level = thinking_level if "gemini-3" in self.model else None
        return backend

    def start(self, instructions, context, declarations):
        try:
            credentials, adc_project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            project = self.project or adc_project
            if not project:
                raise ModelError("Vertex AI project could not be resolved from ADC or GOOGLE_CLOUD_PROJECT.")
            client = genai.Client(vertexai=True, project=project, location=self.location, credentials=credentials,
                                  http_options=types.HttpOptions(api_version="v1", timeout=30000,
                                                                retry_options=types.HttpRetryOptions(attempts=1)))
        except (DefaultCredentialsError, RefreshError, TransportError, errors.APIError) as error:
            raise _provider_error(error) from None
        return _VertexSession(client, self.model, instructions, context, declarations, self.deadline,
                              self.output_tokens, self.thinking_level)


class _VertexSession:
    def __init__(self, client, model, instructions, context, declarations, deadline=None, output_tokens=2048,
                 thinking_level=None):
        self.client, self.model = client, model
        self.deadline = deadline
        self.contents = [types.Content(role="user", parts=[types.Part.from_text(text=json.dumps(context))])]
        self.config = types.GenerateContentConfig(
            system_instruction=instructions, max_output_tokens=output_tokens,
            thinking_config=types.ThinkingConfig(thinking_level=thinking_level) if thinking_level else None,
            tools=[types.Tool(function_declarations=[types.FunctionDeclaration(**item) for item in declarations])],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="ANY")),
        )

    def next_turn(self, feedback):
        if feedback:
            parts = [types.Part(function_response=types.FunctionResponse(name=call.name, id=call.call_id, response=reply))
                     for call, reply in feedback]
            self.contents.append(types.Content(role="user", parts=parts))
        config = self.config
        if self.deadline is not None:
            remaining_ms = int((self.deadline - monotonic()) * 1000)
            if remaining_ms <= 0:
                raise ModelError("The investigation deadline elapsed before the Vertex AI call.", category="investigation_deadline")
            config = config.model_copy(update={"http_options": types.HttpOptions(
                timeout=min(30000, remaining_ms), retry_options=types.HttpRetryOptions(attempts=1))})
        try:
            response = self.client.models.generate_content(model=self.model, contents=self.contents, config=config)
        except Exception as error:
            # The SDK can propagate transport exceptions from more than one HTTP backend.
            raise _provider_error(error) from None
        calls = tuple(ModelCall(call.name or "", dict(call.args or {}), call.id) for call in response.function_calls or ())
        if calls and response.candidates and response.candidates[0].content:
            # Preserve provider signatures in the in-memory conversation for subsequent tool turns.
            self.contents.append(response.candidates[0].content)
        names = {"prompt_token_count": "input_tokens", "candidates_token_count": "output_tokens",
                 "thoughts_token_count": "thinking_tokens", "total_token_count": "total_tokens"}
        usage = {name: count for field, name in names.items()
                 if (count := getattr(response.usage_metadata, field, None)) is not None}
        finish = response.candidates[0].finish_reason if response.candidates else None
        return ModelTurn(calls, usage or None, getattr(finish, "value", str(finish)) if finish else None)

    def close(self):
        self.client.close()
