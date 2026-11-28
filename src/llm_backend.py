"""供多个流水线阶段共享的轻量 OpenAI-compatible LLM backend。"""

from __future__ import annotations

import json
import os
import re
import shlex
import time
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from typing import Literal, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


SchemaMode = Literal["json_schema", "json_object"]
MessageRole = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class LLMTool:
    """发送给模型的一项函数工具定义。"""

    name: str
    description: str
    parameters: Mapping[str, object]


@dataclass(frozen=True)
class LLMToolCall:
    """模型请求执行的一次函数调用。"""

    id: str
    name: str
    arguments: Mapping[str, object]


@dataclass(frozen=True)
class LLMMessage:
    """一条可表示普通内容、工具调用或工具结果的对话消息。"""

    role: MessageRole
    content: str | None = None
    tool_calls: tuple[LLMToolCall, ...] = ()
    tool_call_id: str | None = None
    reasoning_content: str | None = None


@dataclass(frozen=True)
class LLMResponse:
    """模型的一轮响应；包含最终文本或一个以上工具调用。"""

    content: str | None
    model: str
    tool_calls: tuple[LLMToolCall, ...] = ()
    metadata: Mapping[str, object] = field(default_factory=dict)
    reasoning_content: str | None = None


class LLMBackend(Protocol):
    """由具体 LLM backend 实现的 provider-neutral 接口。"""

    def generate(
        self,
        messages: Sequence[LLMMessage],
        *,
        tools: Sequence[LLMTool] = (),
        response_schema: Mapping[str, object] | None = None,
    ) -> LLMResponse:
        """生成一轮文本或原生工具调用响应。"""

        ...


class LLMBackendError(RuntimeError):
    """LLM 请求失败或响应格式无效时抛出的异常。"""

    def __init__(self, message: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(message)
        # 仅由 backend 构造的脱敏诊断可落盘；旧调用方的任意异常文本不自动公开。
        self.details = dict(details or {})


def _redact_diagnostic(value: object, api_key: str) -> str:
    """脱敏后再截断，避免截断的密钥前缀泄漏；不记录任意响应对象。"""
    text = str(value).replace(api_key, "[REDACTED]")
    text = re.sub(r"https?://[^\s<>\"']+", "[URL REDACTED]", text, flags=re.I)
    text = re.sub(r"\bBearer\s+[^\s,;\"']+", "Bearer [REDACTED]", text, flags=re.I)
    text = re.sub(
        r"(\b(?:api[_-]?key|access[_-]?token|token|password|secret|authorization)"
        r"[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)",
        r"\1[REDACTED]", text, flags=re.I,
    )
    text = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", text)
    text = " ".join(text.split())
    return text if len(text) <= 2000 else text[:2000] + " [truncated]"


class OpenAICompatibleBackend:
    """供 OpenAI、DeepSeek 和兼容 relay 共用的 HTTP backend。"""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str,
        schema_mode: SchemaMode = "json_schema",
        timeout: float = 60.0,
        thinking: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        """保存经过基本校验的 provider 配置。"""

        # 提前拒绝无效配置，避免问题延迟到首次网络请求才暴露。
        if not api_key:
            raise ValueError("api_key must not be empty")
        if not model:
            raise ValueError("model must not be empty")
        if schema_mode not in ("json_schema", "json_object"):
            raise ValueError(f"unsupported schema mode: {schema_mode}")
        if thinking is not None and thinking not in ("enabled", "disabled"):
            raise ValueError("thinking must be enabled or disabled")
        if reasoning_effort is not None and reasoning_effort not in ("low", "high", "max"):
            raise ValueError("reasoning_effort must be low, high or max")
        if thinking == "disabled" and reasoning_effort is not None:
            raise ValueError("reasoning_effort requires thinking mode")

        # base_url 只接受明确的 HTTP(S) 地址，并统一移除结尾斜杠。
        normalized_url = base_url.rstrip("/")
        if urlparse(normalized_url).scheme not in ("http", "https"):
            raise ValueError(f"base_url must use http or https: {base_url}")

        self._api_key = api_key
        self.model = model
        self.base_url = normalized_url
        self.schema_mode = schema_mode
        self.timeout = timeout
        self.thinking = thinking
        self.reasoning_effort = reasoning_effort

    @classmethod
    def openai(
        cls,
        *,
        api_key: str,
        model: str,
        timeout: float = 60.0,
    ) -> OpenAICompatibleBackend:
        """创建使用 OpenAI Chat Completions endpoint 的 backend。"""

        return cls(
            api_key=api_key,
            model=model,
            base_url="https://api.openai.com/v1",
            schema_mode="json_schema",
            timeout=timeout,
        )

    @classmethod
    def deepseek(
        cls,
        *,
        api_key: str,
        model: str,
        timeout: float = 60.0,
    ) -> OpenAICompatibleBackend:
        """创建使用 DeepSeek OpenAI-compatible endpoint 的 backend。"""

        return cls(
            api_key=api_key,
            model=model,
            base_url="https://api.deepseek.com",
            schema_mode="json_object",
            timeout=timeout,
        )

    @classmethod
    def relay(
        cls,
        *,
        api_key: str,
        model: str,
        base_url: str,
        schema_mode: SchemaMode = "json_schema",
        timeout: float = 60.0,
    ) -> OpenAICompatibleBackend:
        """创建使用自定义 OpenAI-compatible endpoint 的 backend。"""

        return cls(
            api_key=api_key,
            model=model,
            base_url=base_url,
            schema_mode=schema_mode,
            timeout=timeout,
        )

    def generate(
        self,
        messages: Sequence[LLMMessage],
        *,
        tools: Sequence[LLMTool] = (),
        response_schema: Mapping[str, object] | None = None,
    ) -> LLMResponse:
        """发送一轮 Chat Completions 请求并解析文本或工具调用。"""

        # 对话消息和工具定义先经过本地序列化校验，再进入网络 payload。
        payload_messages = [_message_to_data(message) for message in messages]
        payload: dict[str, object] = {
            "model": self.model,
            "messages": payload_messages,
            "stream": False,
        }
        if tools:
            payload["tools"] = _tools_to_data(tools)
        # Only explicitly configured providers receive DeepSeek's thinking fields.
        if self.thinking is not None:
            payload["thinking"] = {"type": self.thinking}
        if self.reasoning_effort is not None:
            payload["reasoning_effort"] = self.reasoning_effort

        # Structured output 保留旧 backend 行为，与工具调用能力彼此独立。
        if response_schema is not None:
            if self.schema_mode == "json_schema":
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "stage_output",
                        "schema": dict(response_schema),
                        "strict": True,
                    },
                }
            else:
                payload["response_format"] = {"type": "json_object"}
                payload_messages.insert(
                    0,
                    {
                        "role": "system",
                        "content": (
                            "Return only a JSON object matching this JSON Schema: "
                            + json.dumps(response_schema, ensure_ascii=False)
                        ),
                    },
                )

        # 请求仍使用标准库发送，避免为单一 HTTP 调用增加外部依赖。
        request = Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        started = time.monotonic()
        context: dict[str, object] = {
            "model": self.model,
            "endpoint_host": urlparse(self.base_url).hostname,
            "timeout_seconds": self.timeout,
        }

        def failure(category: str, message: str, cause: Exception) -> LLMBackendError:
            details = dict(context, category=category, message=message,
                           cause_type=type(cause).__name__,
                           elapsed_seconds=round(time.monotonic() - started, 3))
            details = {key: _redact_diagnostic(value, self._api_key) if isinstance(value, str) else value
                       for key, value in details.items()}
            return LLMBackendError(details["message"], details=details)

        def response_headers(headers) -> None:
            if headers is not None:
                for name in ("x-request-id", "request-id", "x-amzn-requestid", "cf-ray"):
                    if headers.get(name):
                        context["request_id"] = headers.get(name)
                        break
                if headers.get("retry-after"):
                    context["retry_after"] = headers.get("retry-after")

        def provider_error(data: object) -> None:
            # 只提取标准错误字段，不保存请求回显、响应正文或任意 header。
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, str):
                context["provider_message"] = error
            elif isinstance(error, dict):
                for name in ("message", "type", "code", "param"):
                    if isinstance(error.get(name), (str, int)):
                        context[f"provider_{name}"] = error[name]

        # 将 provider、网络、超时和响应读取错误统一转换为 LLMBackendError。
        try:
            with urlopen(request, timeout=self.timeout) as response:
                response_headers(response.headers)
                data = json.load(response)
                request_id = response.headers.get("x-request-id")
        except HTTPError as error:
            context["http_status"] = error.code
            response_headers(error.headers)
            try:
                # 限制错误正文读取量；过大或非 JSON 的页面不直接写入报告。
                body = error.read(65537)
                if len(body) > 65536:
                    context["error_body_status"] = "too_large"
                else:
                    provider_error(json.loads(body))
            except (OSError, HTTPException, UnicodeDecodeError, json.JSONDecodeError) as body_error:
                context["error_body_status"] = type(body_error).__name__
            finally:
                error.close()
            raise failure("http_error", f"LLM API returned HTTP {error.code}: {error.reason}", error) from error
        except TimeoutError as error:
            raise failure("timeout", f"LLM API response timed out after {self.timeout:g} seconds", error) from error
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise failure("timeout", f"LLM API response timed out after {self.timeout:g} seconds", error.reason) from error
            raise failure("connection_error", f"cannot reach LLM API: {error.reason}",
                          error.reason if isinstance(error.reason, Exception) else error) from error
        except (OSError, HTTPException, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise failure("response_read_error", f"cannot read LLM API response: {error}", error) from error

        try:
            return _parse_response(data, configured_model=self.model, request_id=request_id)
        except LLMBackendError as error:
            provider_error(data)
            raise failure("invalid_response", str(error), error) from error


def load_selected_env(path, key_name):
    """显式读取选定密钥的单行字面值，不 source 文件、不执行插值、不打印内容。"""
    pattern = re.compile(r"(?:export\s+)?" + re.escape(key_name) + r"\s*=\s*(.*)")
    selected = None
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = pattern.fullmatch(line.strip())
        if match:
            words = shlex.split(match.group(1), comments=True)
            if len(words) != 1 or not words[0] or "$" in words[0]:
                raise ValueError("unsupported selected credential syntax")
            selected = words[0]
    if selected is None:
        raise ValueError("selected credential is missing from env file")
    os.environ[key_name] = selected


def load_llm_backend(
    config_path: Path,
    *,
    provider: str | None = None,
) -> OpenAICompatibleBackend:
    """从 TOML 配置加载选定的 OpenAI-compatible provider。"""

    # 配置文件只保存环境变量名称，不直接读取或打印密钥内容。
    with config_path.open("rb") as config_file:
        config = tomllib.load(config_file)

    provider_name = provider or _required_string(config, "provider")
    providers = config.get("providers")
    if not isinstance(providers, dict):
        raise ValueError("LLM config must contain a [providers] table")

    # Provider 必须显式存在，避免拼写错误时静默回退到其他模型。
    provider_config = providers.get(provider_name)
    if not isinstance(provider_config, dict):
        raise ValueError(f"unknown LLM provider: {provider_name}")

    key_env = _required_string(provider_config, "api_key_env")
    api_key = os.environ.get(key_env)
    if not api_key:
        raise ValueError(f"environment variable {key_env} is not set")

    # schema_mode 与 timeout 在构造 backend 前完成类型和值域检查。
    schema_mode = provider_config.get("schema_mode", "json_schema")
    if schema_mode not in ("json_schema", "json_object"):
        raise ValueError(f"unsupported schema mode: {schema_mode}")

    timeout = provider_config.get("timeout", 60.0)
    if (
        not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or timeout <= 0
    ):
        raise ValueError(f"invalid timeout for provider {provider_name}: {timeout}")

    return OpenAICompatibleBackend(
        api_key=api_key,
        model=_required_string(provider_config, "model"),
        base_url=_required_string(provider_config, "base_url"),
        schema_mode=schema_mode,
        timeout=float(timeout),
        thinking=provider_config.get("thinking"),
        reasoning_effort=provider_config.get("reasoning_effort"),
    )


def _message_to_data(message: LLMMessage) -> dict[str, object]:
    """把一条内部消息转换为 Chat Completions 消息。"""

    if message.reasoning_content is not None:
        if message.role != "assistant" or not isinstance(message.reasoning_content, str):
            raise ValueError("reasoning_content must be a string on an assistant message")
    # system/user 消息必须包含普通文本，且不能携带工具专用字段。
    if message.role in ("system", "user"):
        if message.content is None:
            raise ValueError(f"{message.role} message content must not be None")
        if message.tool_calls or message.tool_call_id is not None:
            raise ValueError(f"{message.role} message cannot contain tool fields")
        return {"role": message.role, "content": message.content}

    # assistant 消息可以是最终文本、工具调用，或兼有 provider 允许的两者。
    if message.role == "assistant":
        if message.content is None and not message.tool_calls:
            raise ValueError("assistant message must contain content or tool_calls")
        if message.tool_call_id is not None:
            raise ValueError("assistant message cannot contain tool_call_id")
        data: dict[str, object] = {
            "role": "assistant",
            "content": message.content,
        }
        if message.reasoning_content is not None:
            data["reasoning_content"] = message.reasoning_content
        if message.tool_calls:
            data["tool_calls"] = [
                _tool_call_to_data(tool_call)
                for tool_call in message.tool_calls
            ]
        return data

    # tool 消息必须携带对应调用 ID 和序列化后的工具结果文本。
    if message.role == "tool":
        if message.content is None:
            raise ValueError("tool message content must not be None")
        if not message.tool_call_id:
            raise ValueError("tool message must contain tool_call_id")
        if message.tool_calls:
            raise ValueError("tool message cannot contain tool_calls")
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": message.content,
        }

    # Literal 之外的值仍可能在无静态类型检查的调用方中出现。
    raise ValueError(f"unsupported message role: {message.role!r}")


def _tools_to_data(tools: Sequence[LLMTool]) -> list[dict[str, object]]:
    """序列化工具定义，并拒绝空名称和重复名称。"""

    # 工具名称是 Agent dispatch 的稳定键，必须在一次请求中保持唯一。
    names: set[str] = set()
    result: list[dict[str, object]] = []
    for tool in tools:
        if not tool.name:
            raise ValueError("tool name must not be empty")
        if tool.name in names:
            raise ValueError(f"duplicate tool name: {tool.name}")
        names.add(tool.name)
        result.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": dict(tool.parameters),
                },
            }
        )
    return result


def _tool_call_to_data(tool_call: LLMToolCall) -> dict[str, object]:
    """把历史中的工具调用恢复为 assistant tool_calls 格式。"""

    # arguments 必须重新编码为 API 要求的 JSON 字符串。
    return {
        "id": tool_call.id,
        "type": "function",
        "function": {
            "name": tool_call.name,
            "arguments": json.dumps(
                dict(tool_call.arguments),
                ensure_ascii=False,
            ),
        },
    }


def _required_string(values: Mapping[str, object], key: str) -> str:
    """读取配置中的必需非空字符串。"""

    value = values.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"LLM config field {key!r} must be a non-empty string")
    return value.strip()


def _parse_response(
    data: object,
    *,
    configured_model: str,
    request_id: str | None,
) -> LLMResponse:
    """解析 Chat Completions 的文本或原生工具调用响应。"""

    # 第一层结构必须包含至少一个 completion choice。
    if not isinstance(data, dict):
        raise LLMBackendError("LLM API response must be a JSON object")
    choices = data.get("choices")
    if (
        not isinstance(choices, list)
        or not choices
        or not isinstance(choices[0], dict)
    ):
        raise LLMBackendError("LLM API response has no completion choice")

    # assistant content 在工具调用轮可以为 null，但其他类型仍然非法。
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict):
        raise LLMBackendError("LLM API response has no assistant message")
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise LLMBackendError("LLM API response content must be a string or null")
    reasoning_content = message.get("reasoning_content")
    if reasoning_content is not None and not isinstance(reasoning_content, str):
        raise LLMBackendError("LLM API response reasoning_content must be a string or null")

    # tool_calls 缺失时视为空；存在时逐项严格解析函数名和 JSON arguments。
    raw_tool_calls = message.get("tool_calls", [])
    if not isinstance(raw_tool_calls, list):
        raise LLMBackendError("LLM API response tool_calls must be a list")
    tool_calls = tuple(
        _parse_tool_call(item, index)
        for index, item in enumerate(raw_tool_calls)
    )
    if content is None and not tool_calls:
        raise LLMBackendError(
            "LLM API response contains neither content nor tool_calls"
        )

    # 保留 provider 返回的模型、停止原因、用量和 request ID 供实验记录。
    response_model = data.get("model")
    metadata = {
        "id": data.get("id"),
        "finish_reason": choice.get("finish_reason"),
        "usage": data.get("usage"),
        "request_id": request_id,
    }
    return LLMResponse(
        content=content,
        model=(
            response_model
            if isinstance(response_model, str)
            else configured_model
        ),
        tool_calls=tool_calls,
        metadata=metadata,
        reasoning_content=reasoning_content,
    )


def _parse_tool_call(data: object, index: int) -> LLMToolCall:
    """解析并校验响应中的一项 function tool call。"""

    # 当前 backend 只支持 function 类型，拒绝静默接受未知工具类型。
    if not isinstance(data, dict):
        raise LLMBackendError(f"tool_calls[{index}] must be an object")
    if data.get("type") != "function":
        raise LLMBackendError(f"tool_calls[{index}] is not a function call")

    tool_call_id = data.get("id")
    function = data.get("function")
    if not isinstance(tool_call_id, str) or not tool_call_id:
        raise LLMBackendError(f"tool_calls[{index}].id must be a non-empty string")
    if not isinstance(function, dict):
        raise LLMBackendError(f"tool_calls[{index}].function must be an object")

    # function.name 是 dispatch key；arguments 必须是编码 JSON object 的字符串。
    name = function.get("name")
    raw_arguments = function.get("arguments")
    if not isinstance(name, str) or not name:
        raise LLMBackendError(
            f"tool_calls[{index}].function.name must be a non-empty string"
        )
    if not isinstance(raw_arguments, str):
        raise LLMBackendError(
            f"tool_calls[{index}].function.arguments must be a string"
        )
    try:
        arguments = json.loads(raw_arguments)
    except json.JSONDecodeError as error:
        raise LLMBackendError(
            f"tool_calls[{index}].function.arguments is not valid JSON: {error}"
        ) from error
    if not isinstance(arguments, dict):
        raise LLMBackendError(
            f"tool_calls[{index}].function.arguments must decode to an object"
        )

    return LLMToolCall(
        id=tool_call_id,
        name=name,
        arguments=arguments,
    )
