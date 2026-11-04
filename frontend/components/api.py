"""Thin API client for the dashboard. Every number shown in the UI comes from these calls."""
from __future__ import annotations

import os
from typing import Any

import httpx
import streamlit as st

BASE = os.environ.get("API_BASE_URL", "http://localhost:8000")


class ApiError(Exception):
    def __init__(self, status: int, payload: Any):
        self.status = status
        self.payload = payload if isinstance(payload, dict) else {"message": str(payload)}
        super().__init__(self.payload.get("message") or str(payload))


def _handle(r: httpx.Response) -> Any:
    try:
        body = r.json()
    except ValueError:
        body = {"message": r.text[:500]}
    if r.status_code >= 400:
        if isinstance(body, dict) and isinstance(body.get("detail"), dict):
            body = body["detail"]
        elif isinstance(body, dict) and "detail" in body:
            body = {"message": str(body["detail"])}
        raise ApiError(r.status_code, body)
    return body


def get(path: str, timeout: float = 60, **params) -> Any:
    params = {k: v for k, v in params.items() if v not in (None, "", [])}
    try:
        return _handle(httpx.get(f"{BASE}{path}", params=params, timeout=timeout))
    except httpx.TransportError as exc:
        raise ApiError(0, {"message": f"API not reachable at {BASE}: {exc}",
                           "remediation": "start the API: uvicorn backend.main:app --port 8000"})


def post(path: str, json: dict | None = None, timeout: float = 600, **params) -> Any:
    try:
        return _handle(httpx.post(f"{BASE}{path}", json=json, params=params, timeout=timeout))
    except httpx.TransportError as exc:
        raise ApiError(0, {"message": f"API not reachable at {BASE}: {exc}"})


def raw(path: str, **params) -> bytes:
    r = httpx.get(f"{BASE}{path}", params=params, timeout=300)
    if r.status_code >= 400:
        raise ApiError(r.status_code, {"message": r.text[:300]})
    return r.content


@st.cache_data(ttl=30, show_spinner=False)
def cached_get(path: str, **params) -> Any:
    return get(path, **params)


def safe(path: str, **params) -> tuple[Any, ApiError | None]:
    try:
        return get(path, **params), None
    except ApiError as e:
        return None, e
