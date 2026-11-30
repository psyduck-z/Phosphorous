"""Every test runs with the network cut off.

Phosphorus must work fully offline: reading the screen (the OCR model is in the
app), saving screenshots, filling in Answers.xlsx, stitching long questions.
Only the optional update check goes online, and its tests use fakes. Any test
that tries to connect anywhere fails here.
"""

import socket

import pytest


class NetworkUsed(AssertionError):
    pass


def _blocked(*a, **k):
    raise NetworkUsed(f"tried to use the network: {a[:2]}")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
