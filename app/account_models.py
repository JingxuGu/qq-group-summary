"""Resolve a user's model on every generation so scheduled jobs see saved changes."""
import asyncio
import ipaddress
import json
import socket
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

import httpx

from app.llm.provider import LLMError, LocalModelUnavailable, _strip_code_fence
from app.llm.failover import FailoverLLM


LOCAL_BASE_URL = "http://127.0.0.1:3001/v1"
LOCAL_MODEL = "qwen3.8-27b"
LOCAL_KEY_FILE = "new-api-qwen.key"
LOCAL_UNAVAILABLE = ("Local Qwen could not return a usable response. "
                     "A research workload may be using the GPU, or the model service may be unavailable.")


def validate_endpoint(value):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or "\\" in value or any(ord(ch) < 33 for ch in value)):
        raise ValueError("Enter a public HTTPS API base URL without credentials, query or fragment.")
    port = url.port
    if port == 0:
        raise ValueError("Invalid endpoint port")
    return value.rstrip("/")


def public_address(host, port):
    records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(record[4][0]) for record in records]
    if not addresses or any(not addr.is_global or addr.is_multicast for addr in addresses):
        raise ValueError("Custom APIs must use a public HTTPS endpoint.")
    return str(addresses[0])


@dataclass
class AccountProvider:
    name: str
    model: str
    base_url: str
    api_key: str = field(repr=False)
    local: bool = False

    async def complete(self, messages):
        url = httpx.URL(self.base_url + "/chat/completions")
        headers = {"Authorization": "Bearer " + self.api_key}
        extensions = {}
        if not self.local:
            validate_endpoint(self.base_url)
            # Connect to the checked address and verify TLS for the original hostname.
            address = await asyncio.to_thread(public_address, url.host, url.port or 443)
            headers["Host"] = url.netloc.decode("ascii")
            extensions["sni_hostname"] = url.raw_host.decode("ascii")
            url = url.copy_with(host=address)
        body = {"model": self.model, "messages": messages, "temperature": 0.1,
                "response_format": {"type": "json_object"}}
        if self.local:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(100, connect=8), trust_env=False) as client:
                async with client.stream("POST", url, headers=headers, json=body, extensions=extensions) as response:
                    if self.local and response.status_code in (401, 403):
                        raise LocalModelUnavailable("The local Qwen gateway rejected its credential. Check the site's Local Qwen settings.")
                    if not response.is_success:
                        raise LLMError(f"{self.name}: HTTP {response.status_code}")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 2_000_000:
                            raise LLMError("Provider response too large")
            result = json.loads(_strip_code_fence(json.loads(data)["choices"][0]["message"]["content"]))
            if not isinstance(result, dict):
                raise ValueError("Expected a JSON object")
            return result
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise LLMError("Provider did not return a valid completion") from exc

    async def generate_json(self, *, system_prompt, user_content):
        return await self.complete([{"role":"system","content":system_prompt},
                                    {"role":"user","content":user_content}])


class PersonalLLM:
    def __init__(self, accounts, uid, *, local_only=False, summary_fallback=False):
        self.accounts = accounts
        self.uid = uid
        self.local_only = local_only
        self.summary_fallback = summary_fallback

    async def generate_validated(self, **arguments):
        provider = self.accounts.local_provider() if self.local_only else self.accounts.provider_for(self.uid)
        fallback = self.summary_fallback and not provider.local
        runner = FailoverLLM(provider, primary_retries=0 if fallback else 1, retry_delay=1.0)
        try:
            return await runner.generate_validated(**arguments)
        except LLMError as exc:
            if provider.local:
                if isinstance(exc.__cause__, LocalModelUnavailable):
                    raise exc.__cause__
                raise LocalModelUnavailable(LOCAL_UNAVAILABLE) from exc
            if not fallback:
                raise
        try:
            local = self.accounts.local_provider()
        except LocalModelUnavailable as exc:
            raise LocalModelUnavailable("Your configured API failed. " + str(exc)) from exc
        try:
            value, result = await FailoverLLM(local, primary_retries=0).generate_validated(**arguments)
        except LLMError as exc:
            reason = str(exc.__cause__) if isinstance(exc.__cause__, LocalModelUnavailable) else LOCAL_UNAVAILABLE
            raise LocalModelUnavailable("Your configured API failed. " + reason) from exc
        return value, replace(result, attempts=result.attempts + 1, used_fallback=True)
