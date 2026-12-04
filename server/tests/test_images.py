"""Images: uploading, fetching, and every place an image can appear."""

import datetime as dt
import io
import json

import pillow_heif
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import contract
from helpers import empty, fails, ok
from june_server.app import create_app
from test_chat import send

pillow_heif.register_heif_opener()

TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "HEIF": "image/heic"}


def picture(kind="JPEG", size=(1200, 800), turned=False) -> bytes:
    image = Image.new("RGB", size, "#9DB4C8")
    out = io.BytesIO()
    if turned:
        # Stored sideways, with a note to turn it: what phone cameras do.
        exif = Image.Exif()
        exif[0x0112] = 6
        image.save(out, kind, exif=exif)
    else:
        image.save(out, kind)
    return out.getvalue()


def upload(client, data, content_type="image/jpeg"):
    return client.post("/v1/uploads", content=data, headers={"Content-Type": content_type})


def fetch(client, image_id, size=None):
    response = client.get(f"/v1/uploads/{image_id}", params={"size": size} if size else None)
    assert response.status_code == 200, response.text
    with Image.open(io.BytesIO(response.content)) as image:
        return response, image.format, image.size


# --- uploading and fetching -------------------------------------------------


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "HEIF"])
def test_upload_then_fetch(client, kind):
    data = picture(kind)
    ref = ok(upload(client, data, TYPES[kind]), contract.IMAGE_REF)
    assert (ref["width"], ref["height"]) == (1200, 800)
    assert "alt" not in ref  # June has not described it yet

    full, full_kind, full_size = fetch(client, ref["id"])
    assert full.content == data  # the server stores what it gets
    assert full.headers["content-type"] == TYPES[kind]
    assert (full_kind, full_size) == (kind, (1200, 800))
    assert fetch(client, ref["id"], "full")[0].content == data

    thumb, thumb_kind, thumb_size = fetch(client, ref["id"], "thumb")
    assert thumb_size == (480, 320)  # longest side 480, same shape
    assert thumb_kind == ("PNG" if kind == "PNG" else "JPEG")
    assert thumb.headers["content-type"] == TYPES[thumb_kind]
    assert fetch(client, ref["id"], "thumb")[0].content == thumb.content


def test_a_small_image_is_not_blown_up(client):
    ref = upload(client, picture(size=(300, 200))).json()
    assert fetch(client, ref["id"], "thumb")[2] == (300, 200)


def test_a_sideways_phone_photo_is_measured_and_shown_upright(client):
    ref = ok(upload(client, picture(size=(1200, 800), turned=True)), contract.IMAGE_REF)
    assert (ref["width"], ref["height"]) == (800, 1200)
    assert fetch(client, ref["id"], "thumb")[2] == (320, 480)


def test_what_it_is_comes_from_the_bytes(client):
    ref = upload(client, picture("PNG"), "image/jpeg").json()
    assert fetch(client, ref["id"])[0].headers["content-type"] == "image/png"


def test_uploads_that_are_refused(client):
    fails(upload(client, picture(), "application/octet-stream"), 422, "invalid_request")
    fails(client.post("/v1/uploads", json={"image": "nope"}), 422, "invalid_request")
    fails(upload(client, b"this is not a picture"), 422, "invalid_request")
    fails(upload(client, b""), 422, "invalid_request")
    fails(upload(client, bytes(15 * 1024 * 1024 + 1)), 422, "invalid_request")
    gif = io.BytesIO()
    Image.new("RGB", (10, 10)).save(gif, "GIF")
    fails(upload(client, gif.getvalue()), 422, "invalid_request")


def test_fetching_what_is_not_there(client):
    fails(client.get("/v1/uploads/img_nope"), 404, "not_found")
    ref = upload(client, picture()).json()
    fails(client.get(f"/v1/uploads/{ref['id']}", params={"size": "huge"}), 422, "invalid_request")


def test_images_need_a_token(anon):
    fails(upload(anon, picture()), 401, "unauthorized")
    fails(anon.get("/v1/uploads/img_sample_lake"), 401, "unauthorized")


def test_uploads_survive_a_restart_and_stay_in_the_data_folder(settings):
    def pair(client):
        token = client.post("/v1/pair", json={"code": settings.pair_code, "device_name": "iPhone"}).json()["token"]
        client.headers["Authorization"] = f"Bearer {token}"

    data = picture()
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as first:
        pair(first)
        ref = upload(first, data).json()
        fetch(first, ref["id"], "thumb")
    kept = sorted(path.name for path in (settings.server.data_dir / "uploads").iterdir())
    assert kept == [f"{ref['id']}.jpg", f"{ref['id']}.json", f"{ref['id']}.thumb.jpg"]
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as second:
        pair(second)
        assert fetch(second, ref["id"])[0].content == data
        assert fetch(second, ref["id"], "thumb")[2] == (480, 320)


# --- the sample pictures ----------------------------------------------------


def image_refs(value):
    """Every ImageRef anywhere inside a response."""
    if isinstance(value, dict):
        if str(value.get("id", "")).startswith("img_"):
            yield value
        for inner in value.values():
            yield from image_refs(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from image_refs(inner)


def test_every_sample_image_can_be_fetched_and_is_the_size_it_says(client):
    today = dt.date.today()
    seen = {}
    paths = ["/v1/today", "/v1/chat/messages", "/v1/map"]
    paths += [f"/v1/days/{(today - dt.timedelta(days=back)).isoformat()}" for back in range(30)]
    paths += [f"/v1/wiki/pages/{page['id']}" for page in client.get("/v1/wiki/pages", params={"limit": 100}).json()]
    for path in paths:
        for ref in image_refs(client.get(path).json()):
            contract.check(ref, contract.IMAGE_REF)
            seen[ref["id"]] = ref
    assert len(seen) >= 4
    assert {"alt" in ref for ref in seen.values()} == {True, False}
    for ref in seen.values():
        full, kind, size = fetch(client, ref["id"])
        assert (kind, size) == ("JPEG", (ref["width"], ref["height"]))
        assert max(fetch(client, ref["id"], "thumb")[2]) == 480


# --- chat -------------------------------------------------------------------


def test_a_photo_with_no_words(client):
    ref = upload(client, picture()).json()
    events = send(client, text="", images=[ref["id"]])
    done = events[-1][1]
    assert done["role"] == "june"
    # Your photo is on your message, not on June's reply.
    assert ref not in done.get("images", [])
    yours = ok(client.get("/v1/chat/messages"), [contract.MESSAGE])[-2]
    assert (yours["role"], yours["text"], yours["images"]) == ("you", "", [ref])


def test_june_can_answer_with_a_picture(client):
    replies = [send(client, text="Go on")[-1][1] for _ in range(3)]
    with_pictures = [reply for reply in replies if "images" in reply]
    assert len(with_pictures) == 1
    for ref in with_pictures[0]["images"]:
        fetch(client, ref["id"])
    # The same reply, pictures included, is in the history.
    assert with_pictures[0] in client.get("/v1/chat/messages").json()


def test_a_message_cannot_name_an_image_that_is_not_there(client):
    before = client.get("/v1/chat/messages").json()
    fails(client.post("/v1/chat/messages", json={"text": "Look", "images": ["img_nope"]}), 422, "invalid_request")
    fails(client.post("/v1/chat/messages", json={"text": "  ", "images": []}), 422, "invalid_request")
    assert client.get("/v1/chat/messages").json() == before


# --- wiki -------------------------------------------------------------------


def test_adding_and_removing_page_images(client):
    first, second = upload(client, picture()).json(), upload(client, picture("PNG"), "image/png").json()
    page = ok(client.patch("/v1/wiki/pages/pg_sam", json={"add_image_ids": [first["id"], second["id"]]}), contract.PAGE)
    assert page["images"] == [first, second]

    page = ok(
        client.patch(
            "/v1/wiki/pages/pg_sam",
            json={"remove_image_ids": [first["id"]], "add_facts": [{"text": "Took this at the lake.", "image_id": second["id"]}]},
        ),
        contract.PAGE,
    )
    assert page["images"] == [second]
    assert (page["facts"][-1]["image"], page["facts"][-1]["set_by"]) == (second, "you")

    # Taking the last one away leaves no `images` key at all.
    page = ok(client.patch("/v1/wiki/pages/pg_sam", json={"remove_image_ids": [second["id"]]}), contract.PAGE)
    assert "images" not in page


def test_a_bad_image_patch_changes_nothing(client):
    before = client.get("/v1/wiki/pages/pg_cabin").json()
    fails(client.patch("/v1/wiki/pages/pg_cabin", json={"summary": "x", "add_image_ids": ["img_nope"]}), 422, "invalid_request")
    fails(
        client.patch("/v1/wiki/pages/pg_cabin", json={"add_facts": [{"text": "x", "image_id": "img_nope"}]}),
        422,
        "invalid_request",
    )
    fails(client.patch("/v1/wiki/pages/pg_cabin", json={"summary": "x", "remove_image_ids": ["img_nope"]}), 404, "not_found")
    assert client.get("/v1/wiki/pages/pg_cabin").json() == before


# --- desk -------------------------------------------------------------------


def test_a_task_can_carry_images(client):
    ref = upload(client, picture()).json()
    task = {"title": "Label this photo", "agent_id": "local", "prompt": "What is in it?"}
    ok(client.post("/v1/tasks", json={**task, "images": [ref["id"]]}), contract.TASK)
    fails(client.post("/v1/tasks", json={**task, "images": ["img_nope"]}), 422, "invalid_request")
    assert len(client.get("/v1/tasks").json()) == 5


# --- call -------------------------------------------------------------------


def test_showing_a_photo_during_a_call(client):
    ref = upload(client, picture()).json()
    seen = []
    with client.websocket_connect("/v1/call") as socket:
        assert socket.receive_json() == {"type": "state", "state": "listening"}
        socket.send_json({"type": "image", "id": "img_nope"})  # unknown: June says nothing
        socket.send_json({"type": "image", "id": ref["id"]})
        while True:
            data = json.loads(socket.receive()["text"])  # text only since 0.4: speech is on the phone
            contract.check(data, contract.CALL_DOWN[data["type"]])
            seen.append(data)
            if data == {"type": "state", "state": "listening"}:
                break
    assert [data["state"] for data in seen if data["type"] == "state"] == ["thinking", "speaking", "listening"]
    assert [data["text"] for data in seen if data["type"] == "said"] == ["got it. i can see the photo"]
    cards = [data["card"] for data in seen if data["type"] == "card"]
    assert len(cards) == 1 and cards[0]["image"] == ref
