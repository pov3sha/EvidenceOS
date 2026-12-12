"""Acceptance proof: verify 100% of AI inference runs locally via Ollama with outbound network blocked."""
from __future__ import annotations

import asyncio
import socket

import pytest

from app.core.interfaces import ChatMessage
from app.inference.ollama_gateway import OllamaGateway


@pytest.mark.asyncio
async def test_local_only_inference_succeeds_with_all_non_loopback_network_blocked(monkeypatch) -> None:
    """Block every non-loopback TCP socket connection and poison HTTP_PROXY to prove zero external traffic."""
    monkeypatch.setenv("HTTP_PROXY", "http://198.51.100.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://198.51.100.1:9")

    loop = asyncio.get_running_loop()
    orig_create_conn = loop.create_connection
    orig_sock_connect = socket.socket.connect

    def _is_loopback(host: str | None) -> bool:
        return host in {"127.0.0.1", "localhost", "::1", None}

    async def _guarded_create_connection(protocol_factory, host=None, port=None, **kwargs):
        if host is not None and not _is_loopback(str(host)):
            raise OSError(f"OUTBOUND NETWORK BLOCKED: refused connection to {host}:{port}")
        return await orig_create_conn(protocol_factory, host=host, port=port, **kwargs)

    def _guarded_connect(self, address):
        if isinstance(address, tuple) and address and not _is_loopback(str(address[0])):
            raise OSError(f"OUTBOUND NETWORK BLOCKED: refused socket connect to {address}")
        return orig_sock_connect(self, address)

    monkeypatch.setattr(loop, "create_connection", _guarded_create_connection)
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)

    gw = OllamaGateway()
    try:
        # 1. Local embedding
        vec = await gw.embed_query("home office equipment stipend")
        assert len(vec) == 1024

        # 2. Local cross-encoder reranking
        rr = await gw.rerank(
            "home office stipend",
            ["Full-time remote employees receive a $750 annual home office stipend.", "Cafeteria hours are 11am to 2pm."],
        )
        assert rr[0].reranked is True and rr[0].index == 0 and rr[0].score > 0.8

        # 3. Local generation & independent verification
        ver = await gw.verify_claim(
            "Remote employees receive a $750 annual home office stipend.",
            "All full-time remote employees must receive an annual home office equipment stipend of $750 USD.",
        )
        assert ver.verdict == "supported"
    finally:
        await gw.close()

