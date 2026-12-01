"""Chat: history and the reply stream."""

import pytest

import contract
from helpers import fails, ok


def send(client, **body):
    response = client.post("/v1/chat/messages", json=body)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    # Escaped, so a line separator inside a string can never split an event.
    assert response.content.isascii()
    events = contract.parse_events(response.text)
    for name, data in events:
        assert name in contract.CHAT_EVENTS, f"unknown chat event {name!r}"
        contract.check(data, contract.CHAT_EVENTS[name], f"$<{name}>")
    return events


def test_history_is_oldest_to_newest(client):
    body = ok(client.get("/v1/chat/messages"), [contract.MESSAGE])
    assert len(body) >= 6
    assert {"images" in message for message in body} == {True, False}
    times = [message["created_at"] for message in body]
    assert times == sorted(times)
    assert {message["role"] for message in body} == {"you", "june"}


def test_history_pages_backwards(client):
    everything = client.get("/v1/chat/messages").json()
    newest_two = ok(client.get("/v1/chat/messages", params={"limit": 2}), [contract.MESSAGE])
    assert newest_two == everything[-2:]
    older = ok(
        client.get("/v1/chat/messages", params={"before": newest_two[0]["id"], "limit": 2}),
        [contract.MESSAGE],
    )
    assert older == everything[-4:-2]
    assert client.get("/v1/chat/messages", params={"before": everything[0]["id"]}).json() == []


def test_history_rejects_bad_paging(client):
    fails(client.get("/v1/chat/messages", params={"before": "msg_nope"}), 404, "not_found")
    fails(client.get("/v1/chat/messages", params={"limit": 0}), 422, "invalid_request")


def test_a_reply_streams_and_ends_with_the_whole_message(client):
    events = send(client, text="What's up with the Mac mini?")
    names = [name for name, _ in events]
    assert names.count("done") == 1 and names[-1] == "done"
    assert "delta" in names and "error" not in names

    done = events[-1][1]
    assert done["role"] == "june"
    assert "".join(data["text"] for name, data in events if name == "delta") == done["text"]
    assert [data for name, data in events if name == "memory"] == done["memory"]
    assert [data for name, data in events if name == "tool"] == done["tools"]
    assert [data for name, data in events if name == "skill"] == done["skills"]


def test_text_outside_ascii_survives_the_escaping(client):
    tools = [data["summary"] for name, data in send(client, text="Hello") if name == "tool"]
    assert tools == ["Searched the wiki for \u201cMac mini\u201d"]


def test_the_sample_replies_show_every_event(client):
    names = set()
    for _ in range(3):
        names |= {name for name, _ in send(client, text="And then?")}
    assert names == {"delta", "memory", "tool", "skill", "done"}


def test_both_sides_land_in_the_history(client):
    before = client.get("/v1/chat/messages").json()
    done = send(client, text="Remember the cable.")[-1][1]
    after = ok(client.get("/v1/chat/messages"), [contract.MESSAGE])
    assert after[:-2] == before
    yours, junes = after[-2:]
    assert (yours["role"], yours["text"]) == ("you", "Remember the cable.")
    assert junes == done
    assert len({message["id"] for message in after}) == len(after)


@pytest.mark.parametrize("agent", [None, "local", "claude"])
def test_the_reply_names_the_model_that_answered(client, settings, agent):
    body = {"text": "Hello"} if agent is None else {"text": "Hello", "agent": agent}
    done = send(client, **body)[-1][1]
    expected = settings.claude.default_model if agent == "claude" else settings.gpu.main_model
    assert done["model"] == expected


def test_a_message_needs_text_and_a_known_agent(client):
    fails(client.post("/v1/chat/messages", json={}), 422, "invalid_request")
    fails(client.post("/v1/chat/messages", json={"text": ""}), 422, "invalid_request")
    fails(client.post("/v1/chat/messages", json={"text": "Hi", "agent": "someone"}), 422, "invalid_request")
