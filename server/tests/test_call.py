"""Call: the WebSocket (phase 3, shape may change)."""

import json

import pytest
from starlette.websockets import WebSocketDisconnect

import contract

SECOND = 16_000 * 2  # bytes of 16 kHz mono PCM16


def test_a_call_plays_one_scripted_turn(client):
    seen, audio = [], 0
    with client.websocket_connect("/v1/call") as socket:
        assert socket.receive_json() == {"type": "state", "state": "listening"}
        socket.send_json({"type": "mute", "on": True})
        socket.send_json({"type": "mute", "on": False})
        socket.send_bytes(bytes(3 * SECOND))
        while True:
            message = socket.receive()
            if message.get("bytes") is not None:
                audio += len(message["bytes"])
                continue
            data = json.loads(message["text"])
            assert data.get("type") in contract.CALL_DOWN, f"unknown message {data!r}"
            contract.check(data, contract.CALL_DOWN[data["type"]])
            seen.append(data)
            if data == {"type": "state", "state": "listening"}:
                break

    assert {data["type"] for data in seen} == {"state", "caption", "card"}
    assert [data["state"] for data in seen if data["type"] == "state"] == ["thinking", "speaking", "listening"]
    captions = [data for data in seen if data["type"] == "caption"]
    assert {caption["who"] for caption in captions} == {"you", "june"}
    assert {caption["final"] for caption in captions} == {True, False}
    # Audio comes down as whole 16-bit samples.
    assert audio > 0 and audio % 2 == 0


def test_a_call_needs_a_token(anon):
    with pytest.raises(WebSocketDisconnect) as refused:
        with anon.websocket_connect("/v1/call"):
            pass
    assert refused.value.code == 1008
