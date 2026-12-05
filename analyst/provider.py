"""Bounded chat transports for local Ollama and opt-in Chat Completions providers."""
from dataclasses import dataclass, field
import ipaddress
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from foundation.http import NoRedirect


class ProviderError(ValueError):
    pass


@dataclass(frozen=True)
class Provider:
    kind: str
    model: str
    base_url: str
    key: str = field(default="", repr=False)

    @property
    def external(self):
        return self.kind == "external"

    def reply(self, messages, tools, timeout, *, response_schema=None):
        body = {"model": self.model, "messages": messages, "stream": False}
        if tools:
            body["tools"] = tools
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.external:
            suffix = "/chat/completions"
            if self.key:
                headers["Authorization"] = f"Bearer {self.key}"
        else:
            suffix = "/api/chat"
            body.update(think=False, options={"temperature": 0, "num_ctx": 8192, "num_predict": 512})
            if response_schema is not None:
                body["format"] = response_schema
        request = Request(self.base_url + suffix, json.dumps(body).encode(), headers, method="POST")
        try:
            with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=timeout) as response:
                raw = response.read(512_001)
            if len(raw) > 512_000:
                raise ProviderError("The model response exceeded the size limit.")
            payload = json.loads(raw)
            message = payload["choices"][0]["message"] if self.external else payload["message"]
            if not isinstance(message, dict):
                raise TypeError
            return message
        except HTTPError as exc:
            if not self.external and exc.code == 404:
                raise ProviderError(f"Ollama could not find {self.model}. Pull that model and try again.") from None
            raise ProviderError(f"The configured model returned HTTP {exc.code}.") from None
        except TimeoutError:
            raise ProviderError("The configured model reached the response timeout.") from None
        except (URLError, OSError):
            service = "the configured external model" if self.external else "Ollama on this machine"
            raise ProviderError(f"Could not reach {service}. Check that it is available and retry.") from None
        except (KeyError, IndexError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
            raise ProviderError("The model endpoint returned an invalid chat response.") from None


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def configuration(env=None):
    env = os.environ if env is None else env
    kind = env.get("FANTASY_ANALYST_PROVIDER", "ollama").strip().lower()
    if kind not in {"ollama", "external"}:
        raise ProviderError("Set FANTASY_ANALYST_PROVIDER to ollama or external.")
    external = kind == "external"
    model = env.get("FANTASY_ANALYST_MODEL", "" if external else "qwen3:4b-instruct").strip()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:+-]{0,149}", model):
        raise ProviderError("Set FANTASY_ANALYST_MODEL to a tool-capable model name.")
    base = env.get("FANTASY_ANALYST_URL", "https://api.openai.com/v1" if external
                   else "http://127.0.0.1:11434").strip().rstrip("/")
    try:
        parts = urlsplit(base)
        port = parts.port
    except ValueError:
        raise ProviderError("Set a valid FANTASY_ANALYST_URL.") from None
    if (not parts.hostname or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or port == 0):
        raise ProviderError("Set a base URL without credentials, query parameters, or a fragment.")
    if external:
        if parts.scheme != "https":
            raise ProviderError("External analyst providers require an HTTPS base URL.")
    elif (parts.scheme not in {"http", "https"} or not loopback(parts.hostname) or parts.path
          or "cloud" in re.split(r"[/:-]", model.lower())):
        raise ProviderError("Ollama mode requires a loopback URL and a local model tag.")
    key = env.get("FANTASY_ANALYST_API_KEY", "").strip() if external else ""
    if any(char in key for char in "\r\n"):
        raise ProviderError("Set a valid FANTASY_ANALYST_API_KEY.")
    return Provider(kind, model, base, key)
