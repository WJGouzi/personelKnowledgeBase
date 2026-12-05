import copy
import hashlib
import json
import logging
import math
import time
from contextlib import nullcontext
from urllib.parse import urlparse

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy.exc import SQLAlchemyError

from kb.database import model_configuration_state
from kb.models import Connection, Model, ModelCall, ModelCallContext, Route

PURPOSES = {
    "chat": "chat",
    "wiki": "chat",
    "compare": "chat",
    "embedding": "embedding",
    "rerank": "rerank",
}
PARAMETERS = {"temperature", "top_p", "max_tokens", "dimensions"}


class ConfigurationError(ValueError):
    pass


class ProviderError(RuntimeError):
    pass


def validate_endpoint(url):
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("模型平台需要不含凭据、查询参数的 HTTPS API 地址")
    return url.rstrip("/")


class Gateway:
    def __init__(self, factory, cipher, transport=None):
        self.factory = factory
        self.cipher = cipher
        self.transport = transport

    def capture(self, session=None, overrides=None):
        with self.factory.begin() if session is None else nullcontext(session) as session:
            state = model_configuration_state(session)
            result = {
                "revision": state.value["number"],
                "configs": {},
                "errors": {},
                "configured": [],
            }
            for purpose in PURPOSES:
                if session.get(Route, purpose) or (overrides or {}).get(purpose):
                    result["configured"].append(purpose)
                try:
                    result["configs"][purpose] = self._capture(
                        session, purpose, (overrides or {}).get(purpose)
                    )
                except ConfigurationError as error:
                    result["errors"][purpose] = str(error)
            return result

    def snapshot(self, purpose, override=None, execution=None):
        if purpose not in PURPOSES:
            raise ConfigurationError("未知模型任务")
        execution = (
            execution if execution is not None else self.capture(overrides={purpose: override})
        )
        if purpose in execution["errors"]:
            raise ConfigurationError(execution["errors"][purpose])
        configs = copy.deepcopy(execution["configs"][purpose])
        if override and configs[0]["id"] != override:
            raise ConfigurationError("请求指定模型与固定配置不一致")
        for config in configs:
            try:
                config["key"] = self.cipher.decrypt(config.pop("secret").encode()).decode()
            except (InvalidToken, UnicodeError) as error:
                raise ConfigurationError("平台密钥无法解密，请检查密钥配置") from error
            config.update(
                purpose=purpose,
                configuration_revision=execution["revision"],
                job_id=execution.get("job_id"),
                execution_id=execution.get("id"),
            )
        return configs

    def _capture(self, session, purpose, override=None):
        route = session.get(Route, purpose)
        model_id = override or (route.model_id if route else None)
        if not model_id:
            raise ConfigurationError(f"请先配置 {purpose} 任务的模型")
        model = session.get(Model, model_id)
        connection = session.get(Connection, model.connection_id) if model else None
        if not model or not connection or not connection.enabled:
            raise ConfigurationError("模型或平台连接不可用")
        if PURPOSES[purpose] not in model.capabilities:
            raise ConfigurationError("模型未配置当前任务所需能力")
        primary = self._config(model, connection)
        backups = []
        if route and not override and purpose != "embedding":
            for backup_id in route.fallback_ids:
                backup = session.get(Model, backup_id)
                platform = session.get(Connection, backup.connection_id) if backup else None
                if (
                    backup
                    and platform
                    and platform.enabled
                    and platform.allow_fallback
                    and PURPOSES[purpose] in backup.capabilities
                ):
                    backups.append({**self._config(backup, platform), "fallback": True})
        return [primary, *backups]

    def _config(self, model, connection):
        parameters = {key: value for key, value in model.parameters.items() if key in PARAMETERS}
        return {
            "id": model.id,
            "connection_id": connection.id,
            "name": model.name,
            "protocol": connection.protocol,
            "url": connection.base_url,
            "secret": connection.secret,
            "parameters": parameters,
        }

    @staticmethod
    def fingerprint(config):
        identity = {
            "protocol": config["protocol"],
            "url": config["url"],
            "model": config["name"],
            "dimensions": config["parameters"].get("dimensions"),
        }
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def _post(self, config, endpoint, payload):
        started, status, usage = time.monotonic(), 0, {}
        headers = {"Authorization": f"Bearer {config['key']}"}
        if config["protocol"] == "anthropic":
            headers = {"x-api-key": config["key"], "anthropic-version": "2023-06-01"}
        try:
            with self.factory() as session:
                connection = session.get(Connection, config["connection_id"])
                if not connection or not connection.enabled:
                    raise ProviderError("平台连接已禁用，后续调用已停止")
                if config.get("fallback") and not connection.allow_fallback:
                    raise ProviderError("备用平台授权已撤回，禁止发送资料")
            with httpx.Client(
                transport=self.transport, timeout=60, follow_redirects=False, trust_env=False
            ) as client:
                response = client.post(
                    config["url"].rstrip("/") + endpoint, headers=headers, json=payload
                )
                status = response.status_code
                if response.status_code >= 400:
                    raise ProviderError(f"平台请求失败：HTTP {response.status_code}")
                result = response.json()
                reported = result.get("usage", {}) if isinstance(result, dict) else {}
                if not isinstance(reported, dict):
                    reported = {}
                usage = {
                    key: value
                    for key, value in reported.items()
                    if key
                    in {
                        "input_tokens",
                        "output_tokens",
                        "prompt_tokens",
                        "completion_tokens",
                        "total_tokens",
                    }
                    and isinstance(value, int)
                }
                return result
        except (httpx.HTTPError, json.JSONDecodeError) as error:
            raise ProviderError("平台连接超时、网络异常或返回格式不正确") from error
        finally:
            try:
                with self.factory.begin() as session:
                    call = ModelCall(
                        model_id=config["id"],
                        endpoint=endpoint,
                        status_code=status,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        usage=usage,
                    )
                    session.add(call)
                    session.flush()
                    session.add(ModelCallContext(call_id=call.id, details=self.describe(config)))
            except SQLAlchemyError:
                logging.getLogger(__name__).warning("模型调用审计保存失败")

    @staticmethod
    def describe(config):
        return {
            "model_name": config["name"],
            **{
                key: config.get(key)
                for key in (
                    "configuration_revision",
                    "connection_id",
                    "purpose",
                    "job_id",
                    "execution_id",
                )
            },
        }

    def complete(self, purpose, messages, override=None, execution=None):
        failures = []
        for config in self.snapshot(purpose, override, execution):
            try:
                options = {
                    key: value for key, value in config["parameters"].items() if key != "dimensions"
                }
                if config["protocol"] == "anthropic":
                    system = "\n".join(
                        item["content"] for item in messages if item["role"] == "system"
                    )
                    payload = {
                        "model": config["name"],
                        "system": system,
                        "messages": [item for item in messages if item["role"] != "system"],
                        "max_tokens": options.pop("max_tokens", 2000),
                        **options,
                    }
                    result = self._post(config, "/messages", payload)
                    content = "".join(
                        part.get("text", "")
                        for part in result.get("content", [])
                        if part.get("type") == "text"
                    )
                else:
                    result = self._post(
                        config,
                        "/chat/completions",
                        {
                            "model": config["name"],
                            "messages": messages,
                            **options,
                        },
                    )
                    content = result["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise ProviderError("平台未返回有效文本")
                return content, config["id"]
            except (ProviderError, KeyError, IndexError, TypeError) as error:
                failures.append(str(error))
        raise ProviderError("所有允许的平台连接均失败；" + "; ".join(failures))

    def embed(self, texts, execution=None):
        config = self.snapshot("embedding", execution=execution)[0]
        if config["protocol"] != "openai":
            raise ConfigurationError("当前向量适配器要求 OpenAI 兼容 Embedding API")
        payload = {"model": config["name"], "input": texts}
        if "dimensions" in config["parameters"]:
            payload["dimensions"] = config["parameters"]["dimensions"]
        result = self._post(config, "/embeddings", payload)
        try:
            rows = sorted(result["data"], key=lambda row: row["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ValueError("向量返回数量或顺序错误")
            vectors = [row["embedding"] for row in rows]
            dimensions = {len(vector) for vector in vectors}
            if len(dimensions) != 1 or not next(iter(dimensions)):
                raise ValueError("向量维度不一致")
            if not all(
                isinstance(value, (int, float)) and math.isfinite(value)
                for vector in vectors
                for value in vector
            ):
                raise ValueError("向量包含非法值")
        except (KeyError, TypeError, ValueError) as error:
            raise ProviderError("Embedding 返回格式不正确") from error
        return vectors, self.fingerprint(config)

    def rerank(self, query, evidence, execution=None):
        failures = []
        for config in self.snapshot("rerank", execution=execution):
            try:
                if config["protocol"] != "openai":
                    raise ProviderError("当前重排序适配器要求 /rerank 接口")
                result = self._post(
                    config,
                    "/rerank",
                    {
                        "model": config["name"],
                        "query": query,
                        "documents": [item["text"] for item in evidence],
                        "top_n": len(evidence),
                    },
                )
                indices = [row["index"] for row in result["results"]]
                if sorted(indices) != list(range(len(evidence))):
                    raise ValueError("重排序结果不完整")
                return [evidence[index] for index in indices]
            except ProviderError as error:
                failures.append(str(error))
            except (KeyError, IndexError, TypeError, ValueError):
                failures.append("重排序结果格式不正确")
        raise ProviderError("所有允许的重排序平台均失败；" + "; ".join(failures))
