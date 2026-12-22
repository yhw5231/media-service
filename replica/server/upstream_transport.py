"""HTTPX transports implementing configured route order and private relay RPC."""
from __future__ import annotations

import base64
import json
import re
from xml.etree import ElementTree

import httpx

from .relay import MAX_BODY, hub


def business_failed(response):
    """Recognize explicit video failures, including HTTP 200 region errors."""
    if response.status_code != 200:
        return False
    text = re.sub(r"^QZOutputJson\s*=\s*", "", response.text.strip()).rstrip(";").strip()
    try:
        if text.startswith("<"):
            root = ElementTree.fromstring(text)
            data = {child.tag: child.text for child in root}
        else:
            data = json.loads(text)
    except (ValueError, ElementTree.ParseError):
        return False
    # Do not interpret arbitrary JSON 'code' or 'msg' fields as failures.
    return isinstance(data, dict) and data.get("s") == "f" and "em" in data


def encode_request(request, body, config, verify):
    if len(body) > MAX_BODY:
        raise httpx.LocalProtocolError("专属转发请求体不能超过 16 MiB")
    if type(verify) is not bool:
        raise httpx.LocalProtocolError("专属转发仅支持布尔型 TLS 校验配置")
    timeouts = request.extensions.get("timeout", {})
    timeout = min(config["timeout"], max((v for v in timeouts.values() if v is not None), default=config["timeout"]) + 2)
    return {"type": "http", "method": request.method, "url": str(request.url),
            "headers": [[base64.b64encode(k).decode(), base64.b64encode(v).decode()]
                        for k, v in request.headers.raw],
            "body": base64.b64encode(body).decode(), "verify": verify,
            "timeouts": timeouts, "timeout": timeout}, timeout


def decode_response(result):
    try:
        status = result["status"]
        if type(status) is not int or not 100 <= status <= 599:
            raise ValueError("Invalid status")
        body = base64.b64decode(result["body"], validate=True)
        if len(body) > MAX_BODY:
            raise ValueError("Response too large")
        headers = [(base64.b64decode(k, validate=True), base64.b64decode(v, validate=True))
                   for k, v in result["headers"]]
        return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))
    except (KeyError, TypeError, ValueError):
        raise httpx.RemoteProtocolError("专属转发响应格式错误") from None


class RoutedTransport(httpx.BaseTransport):
    def __init__(self, config, options):
        self.config, self.options = config, options
        self.transports = {}

    def transport(self, route):
        if route not in self.transports:
            self.transports[route] = httpx.HTTPTransport(**self.options, trust_env=False,
                proxy=self.config["proxy"] if route == "ordinary" else None)
        return self.transports[route]

    def handle_request(self, request):
        body = request.read()
        routes = self.config["routes"]
        for index, route in enumerate(routes):
            response = None
            try:
                attempt = httpx.Request(request.method, request.url, headers=request.headers,
                                        content=body, extensions=dict(request.extensions))
                if route == "relay":
                    message, timeout = encode_request(attempt, body, self.config, self.options.get("verify", True))
                    response = decode_response(hub.request(self.config["agent"], message, timeout))
                else:
                    response = self.transport(route).handle_request(attempt)
                if index + 1 < len(routes):
                    if response.status_code >= 500:
                        response.close()
                        continue
                    response.read()
                    if business_failed(response):
                        response.close()
                        continue
                response.extensions["upstream_route"] = route
                return response
            except httpx.TransportError:
                if response:
                    response.close()
                if index + 1 == len(routes):
                    raise

    def close(self):
        for transport in self.transports.values():
            transport.close()


class AsyncRoutedTransport(httpx.AsyncBaseTransport):
    def __init__(self, config, options):
        self.config, self.options = config, options
        self.transports = {}

    def transport(self, route):
        if route not in self.transports:
            self.transports[route] = httpx.AsyncHTTPTransport(**self.options, trust_env=False,
                proxy=self.config["proxy"] if route == "ordinary" else None)
        return self.transports[route]

    async def handle_async_request(self, request):
        body = await request.aread()
        routes = self.config["routes"]
        for index, route in enumerate(routes):
            response = None
            try:
                attempt = httpx.Request(request.method, request.url, headers=request.headers,
                                        content=body, extensions=dict(request.extensions))
                if route == "relay":
                    message, timeout = encode_request(attempt, body, self.config, self.options.get("verify", True))
                    response = decode_response(await hub.arequest(self.config["agent"], message, timeout))
                else:
                    response = await self.transport(route).handle_async_request(attempt)
                if index + 1 < len(routes):
                    if response.status_code >= 500:
                        await response.aclose()
                        continue
                    await response.aread()
                    if business_failed(response):
                        await response.aclose()
                        continue
                response.extensions["upstream_route"] = route
                return response
            except httpx.TransportError:
                if response:
                    await response.aclose()
                if index + 1 == len(routes):
                    raise

    async def aclose(self):
        for transport in self.transports.values():
            await transport.aclose()
