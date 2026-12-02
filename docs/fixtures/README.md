# June v0.1 response fixtures

These examples follow the [v0.1 API contract](https://github.com/gi-os/june/blob/ad02e7c43a65780dcfb6fc3a8dc0f45e7c2f84bf/docs/api.md), not the current version of `docs/api.md`. They use invented, generic data and borrow sample content from `MockJuneAPI.swift` where it fits the v0.1 shapes.

Each filename is the HTTP method and route in lowercase, without the `/v1` prefix or query string. For example, `GET /days/{date}` is `get-days-date.json`. The [checker](../../tools/check-fixtures) maps each file to its Draft 2020-12 schema in [schema/](schema/); schemas share types such as Card and Message.

- Ordinary HTTP fixtures contain the JSON response body.
- For HTTP 204, `null` represents **no body**. Do not send `null` over HTTP.
- SSE fixtures contain ordered `{"event": "...", "data": ...}` objects. To replay one, write each name as an `event:` line and encode each data value as a one-line JSON `data:` line, followed by a blank line.
- The phase-3 `GET /call` fixture contains only the server's JSON WebSocket messages, in order. It does not stand in for the handshake or the binary audio frames.

From the repo root:

```sh
python3 -m pip install -r tools/fixtures-requirements.txt
tools/check-fixtures
python3 -m unittest discover -s tools -p 'test_*.py'
```
