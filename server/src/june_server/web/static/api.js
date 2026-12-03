// Talking to June's server. The page lives at <base>/web/, the API at <base>/v1/.
// Every request that isn't a GET carries X-June: 1; the browser adds the page's own Origin.

const BASE = new URL("../v1/", document.baseURI);

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function headersFor(method, body, accept = "application/json") {
  const headers = { Accept: accept };
  if (method !== "GET") headers["X-June"] = "1";
  if (body !== undefined) headers["Content-Type"] = "application/json";
  return headers;
}

async function failure(response) {
  let data = null;
  try {
    data = await response.json();
  } catch {
    // not JSON: say what we know
  }
  const error = data && data.error ? data.error : {};
  return new ApiError(response.status, error.code || "error", error.message || `June answered ${response.status}.`);
}

async function send(method, path, body, accept) {
  let response;
  try {
    response = await fetch(new URL(path, BASE), {
      method,
      headers: headersFor(method, body, accept),
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
  } catch {
    throw new ApiError(0, "offline", "Could not reach June.");
  }
  if (!response.ok) throw await failure(response);
  return response;
}

export async function api(method, path, body) {
  const response = await send(method, path, body);
  if (response.status === 204) return null;
  return response.json();
}

export const get = (path) => api("GET", path);
export const post = (path, body = {}) => api("POST", path, body);
export const del = (path) => api("DELETE", path);

// The exact bytes of a text answer (a proposal's content), to check its SHA-256.
export async function bytes(path) {
  const response = await send("GET", path, undefined, "text/plain");
  return new Uint8Array(await response.arrayBuffer());
}

// A stream of Server-Sent Events from a POST (the chat): yields { event, data }.
export async function* events(path, body) {
  const response = await send("POST", path, body, "text/event-stream");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n/g, "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let name = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith(":")) continue;
        if (line.startsWith("event:")) name = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (data) {
        try {
          yield { event: name, data: JSON.parse(data) };
        } catch {
          // a line we can't read: skip it
        }
      }
    }
  }
}
