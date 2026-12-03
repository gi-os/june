// Passkeys: making one, signing in with it, and approving with it (contract 0.11, Web client).
// An approval's WebAuthn challenge is the SHA-256 of the same bytes the phone signs.

const STORED_ID = "june.passkey";

export function supported() {
  return Boolean(window.PublicKeyCredential && navigator.credentials && window.isSecureContext);
}

export function toBytes(text) {
  const base64 = text.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(base64 + "=".repeat((4 - (base64.length % 4)) % 4));
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

export function toText(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function hex(buffer) {
  return Array.from(new Uint8Array(buffer), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function sha256(bytes) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
}

// This browser's own passkey id, kept when it is made or used, for allowCredentials.
export function ownId() {
  try {
    return localStorage.getItem(STORED_ID);
  } catch {
    return null;
  }
}

function keepId(id) {
  try {
    localStorage.setItem(STORED_ID, id);
  } catch {
    // private mode: the browser will ask which passkey instead
  }
}

export function forgetId() {
  try {
    localStorage.removeItem(STORED_ID);
  } catch {
    // nothing kept
  }
}

// --- making a passkey ---

export async function create(options) {
  const publicKey = {
    ...options,
    challenge: toBytes(options.challenge),
    user: { ...options.user, id: toBytes(options.user.id) },
    excludeCredentials: (options.excludeCredentials || []).map((item) => ({ ...item, id: toBytes(item.id) })),
  };
  const credential = await navigator.credentials.create({ publicKey });
  const response = credential.response;
  keepId(credential.id);
  return {
    id: credential.id,
    rawId: toText(credential.rawId),
    type: credential.type,
    response: {
      clientDataJSON: toText(response.clientDataJSON),
      attestationObject: toText(response.attestationObject),
      transports: typeof response.getTransports === "function" ? response.getTransports() : [],
    },
    authenticatorAttachment: credential.authenticatorAttachment || undefined,
    clientExtensionResults: {},
  };
}

// --- using it ---

export async function assert(challenge, { rpId, userVerification, allow = true }) {
  const publicKey = { challenge, rpId, userVerification, timeout: 300000 };
  const id = allow ? ownId() : null;
  if (id) publicKey.allowCredentials = [{ type: "public-key", id: toBytes(id) }];
  const credential = await navigator.credentials.get({ publicKey });
  const response = credential.response;
  keepId(credential.id);
  return {
    credential_id: toText(credential.rawId),
    authenticator_data: toText(response.authenticatorData),
    client_data_json: toText(response.clientDataJSON),
    signature: toText(response.signature),
  };
}

// --- the bytes an approval covers ---

// The fields an intent v1 has. A field we don't know means June changed: refuse rather than sign it blind.
const INTENT_FIELDS = new Set([
  "v", "proposal_id", "revision", "kind", "tier", "target", "origin", "amount", "currency",
  "digest", "expires_at", "nonce", "trigger", "source",
]);

export function checkIntent(intent) {
  if (!intent || intent.v !== 1) throw new Error("Update June to approve this.");
  for (const key of Object.keys(intent)) {
    if (!INTENT_FIELDS.has(key)) throw new Error("Update June to approve this.");
  }
}

// One flat JSON object, keys sorted, no spaces, raw UTF-8: the contract's canonical form.
export function canonical(fields) {
  const keys = Object.keys(fields).sort();
  const parts = keys.map((key) => {
    const value = fields[key];
    const fine = typeof value === "string" || (Number.isInteger(value) && value >= 0);
    if (!fine) throw new Error("Update June to approve this.");
    return `${JSON.stringify(key)}:${JSON.stringify(value)}`;
  });
  return `{${parts.join(",")}}`;
}

export async function approvalChallenge(intent, decision = "approve", grant = { grant: "once" }) {
  checkIntent(intent);
  const signed = canonical({ ...intent, decision, ...grant });
  return sha256(new TextEncoder().encode(signed));
}
