// June's web client: pair, sign in, Today, chat, approvals with a passkey, and devices.

import { ApiError, bytes, del, events, get, post } from "./api.js";
import * as passkey from "./passkey.js";
import { busy, button, clear, h, safeLink, when } from "./views.js";

const main = document.getElementById("main");
const top = document.getElementById("top");
const banner = document.getElementById("banner");
const toast = document.getElementById("toast");
const waiting = document.getElementById("waiting");

let me = null; // this browser, as GET /devices shows it
let toastTimer = 0;
let polling = 0; // changes with every screen, so a watch for approval stops when the person leaves its screen

function say(text, problem = false) {
  toast.textContent = text;
  toast.classList.toggle("problem", problem);
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.hidden = true;
  }, 6000);
}

function screen(title, ...children) {
  polling += 1;
  const heading = h("h1", { tabindex: "-1" }, title);
  clear(main).append(heading, ...children);
  heading.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function failed(what, problem) {
  if (problem instanceof ApiError && problem.status === 401) {
    signedOut();
    return;
  }
  if (problem instanceof ApiError && problem.code === "not_approved") {
    waitingScreen(); // this browser waits for its owner's OK, or was turned down: that screen says which
    return;
  }
  screen(what, h("p", { class: "problem" }, problem.message || `Could not load ${what}.`), button("Try again", route));
}

// --- signed in or not ---

async function whoAmI() {
  try {
    const devices = await get("devices");
    me = devices.find((device) => device.this_device) || null;
  } catch (problem) {
    if (problem instanceof ApiError && problem.status === 401) me = null;
    else throw problem;
  }
  return me;
}

// The phone may have let this browser in (or taken it out) since the page opened: look at its own record again.
// A problem looking leaves what is shown as it is.
async function refreshMe() {
  try {
    await whoAmI();
  } catch {
    // keep what is shown
  }
  showBanner();
}

function signedOut() {
  me = null;
  top.hidden = true;
  banner.hidden = true;
  welcome();
}

// A look-only browser (scope read) reads, and may only sign out or unpair itself.
function canWrite() {
  return Boolean(me && me.scope === "app");
}

function showBanner() {
  let text = "";
  if (!me) text = "";
  else if (me.scope === "read") text = "This browser can only look.";
  else if (!me.passkey) text = "Create a passkey to approve from this browser.";
  else if (!me.signs) text = "This browser can't approve. Unpair it and pair it again.";
  else if (me.proposal_id) text = "Waiting for a device you already use to let this browser in.";
  banner.textContent = text;
  banner.hidden = !text;
}

async function start() {
  const hash = new URLSearchParams(location.hash.slice(1));
  const code = hash.get("code");
  if (code) history.replaceState(null, "", location.pathname + location.search); // the code stays out of history
  try {
    await whoAmI();
  } catch (problem) {
    failed("June", problem);
    return;
  }
  if (!me) {
    welcome(code || "");
    return;
  }
  if (!me.passkey) {
    makePasskey();
    return;
  }
  route();
}

// --- pairing and signing in ---

function welcome(code = "") {
  top.hidden = true;
  const codeField = h("input", {
    id: "code", name: "code", inputmode: "numeric", autocomplete: "one-time-code", required: true,
    maxlength: "32", value: code, "aria-describedby": "code-help",
  });
  const nameField = h("input", { id: "name", name: "name", required: true, maxlength: "60", value: guessName() });
  const lookOnly = h("input", { id: "look", type: "checkbox" });
  const pairButton = h("button", { type: "submit" }, "Pair");
  const form = h(
    "form", { class: "panel", novalidate: true },
    h("h2", {}, "Pair this browser"),
    h("label", { for: "code" }, "Code"),
    codeField,
    h("p", { id: "code-help", class: "muted" }, "Run june pair on the server to get one."),
    h("label", { for: "name" }, "Name"),
    nameField,
    h("label", { class: "check" }, lookOnly, " Only look, never approve"),
    pairButton,
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const scope = lookOnly.checked ? "read" : "app";
    busy(pairButton, async () => {
      const paired = await post("pair", { code: codeField.value.trim(), device_name: nameField.value.trim(), client: "web", scope });
      if (paired && paired.waiting) {
        me = null; // it waits for its owner's OK: nothing to read yet, only its passkey to make
        makePasskey();
        return;
      }
      await whoAmI();
      makePasskey();
    }, say);
  });
  const signIn = button("Sign in with a passkey", (event) => busy(event.currentTarget, signInWithPasskey, say));
  const children = [form, h("section", { class: "panel" }, h("h2", {}, "Already paired"), h("p", {}, "Use the passkey you made for June."), signIn)];
  if (!passkey.supported()) {
    children.unshift(h("p", { class: "problem" }, "This browser can't use passkeys here. Open June at its https address."));
  }
  screen("June", ...children);
  (code ? nameField : codeField).focus();
}

function guessName() {
  const platform = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
  if (/win/i.test(platform)) return "Windows browser";
  if (/mac/i.test(platform)) return "Mac browser";
  if (/android/i.test(platform)) return "Android browser";
  if (/linux/i.test(platform)) return "Linux browser";
  return "Browser";
}

async function signInWithPasskey() {
  const options = await post("web/session/options");
  const answer = await passkey.assert(passkey.toBytes(options.challenge), {
    rpId: options.rpId, userVerification: options.userVerification, allow: false,
  });
  me = await post("web/session", { assertion: answer });
  say("Signed in.");
  go("today");
}

// Show a screen: through the address, so Back works, or at once when the address is already there.
function go(name) {
  if (location.hash === `#${name}`) route();
  else location.hash = `#${name}`;
}

function makePasskey() {
  top.hidden = true;
  const make = button("Create passkey", (event) => busy(event.currentTarget, async () => {
    const options = await post("web/passkey/options");
    let credential;
    try {
      credential = await passkey.create(options);
    } catch (problem) {
      // The password manager already holds a passkey for June: sign in with that one instead.
      if (problem && problem.name === "InvalidStateError") throw new Error("You already have a passkey for June here. Choose Cancel, then Sign in.");
      throw problem;
    }
    me = await post("web/passkey", { credential });
    say("Passkey created.");
    if (me.waiting) {
      me = null;
      await waitingScreen();
      return;
    }
    go("today");
  }, say));
  // Leave the unfinished pairing: unpair it, so no browser is left half paired, and go back to Pair and Sign in.
  const cancel = button("Cancel", (event) => busy(event.currentTarget, async () => {
    try {
      await del("pair");
    } catch (problem) {
      // A browser that waits for its owner's OK can't unpair itself: it ends within an hour, or the owner removes it.
      if (!(problem instanceof ApiError && problem.code === "not_approved")) throw problem;
    }
    passkey.forgetId();
    signedOut();
  }, say), { class: "quiet" });
  const why = me && me.scope === "read"
    ? "You use it to sign in again on this browser."
    : "You use it to sign in again and to approve what June asks.";
  screen(
    "Create a passkey",
    h("p", {}, why),
    h("div", { class: "actions" }, make, cancel),
    h("p", { class: "muted" }, "Your device asks for your fingerprint, face or PIN. Already have a passkey for June? Choose Cancel, then Sign in."),
  );
}

// --- a browser that waits for its owner's OK ---

// Look again in a few seconds, unless the person has gone to another screen.
function pollLater(run) {
  const mine = polling;
  setTimeout(() => {
    if (mine === polling) run();
  }, 3000);
}

// GET /pair is the one thing a browser that waits may ask. It says what to show: its passkey first, then the code to compare.
async function waitingScreen() {
  top.hidden = true;
  banner.hidden = true;
  let found;
  try {
    found = await get("pair");
  } catch (problem) {
    if (problem instanceof ApiError && problem.status === 401) signedOut();
    else screen("June", h("p", { class: "problem" }, problem.message || "Could not load June."), button("Try again", waitingScreen));
    return;
  }
  if (found.state === "approved") {
    me = null;
    await start();
    return;
  }
  if (found.state !== "waiting") {
    endedScreen();
    return;
  }
  if (!found.check_code) {
    makePasskey(); // no passkey yet: that comes first
    return;
  }
  screen(
    "Waiting for approval on your other phone",
    h("p", {}, "Check that your other phone shows"),
    h("p", { class: "code", "aria-label": found.check_code.replace(/\d/g, "$& ") }, found.check_code),
    h("p", { class: "muted" }, `This browser is called ${found.name}. Waiting up to an hour.`),
  );
  const watch = async () => {
    let now;
    try {
      now = await get("pair");
    } catch {
      pollLater(watch); // a lost connection: look again
      return;
    }
    if (now.state === "waiting") pollLater(watch);
    else if (now.state === "approved") {
      me = null;
      await start();
    } else endedScreen();
  };
  pollLater(watch);
}

function endedScreen() {
  top.hidden = true;
  banner.hidden = true;
  me = null;
  screen(
    "This device wasn't approved. Pair again.",
    h("div", { class: "actions" }, button("Pair again", () => {
      passkey.forgetId();
      welcome();
    })),
  );
}

// --- the screens ---

const VIEWS = { today, chat, approvals, devices };

async function route() {
  if (!me) {
    await start();
    return;
  }
  top.hidden = false;
  showBanner();
  const name = location.hash.slice(1).split("/")[0] || "today";
  const view = VIEWS[name] || today;
  for (const link of document.querySelectorAll("#nav a")) {
    if (link.dataset.view === (VIEWS[name] ? name : "today")) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  await view();
  countWaiting();
}

async function countWaiting() {
  try {
    const list = await get("proposals?status=waiting");
    waiting.textContent = String(list.length);
    waiting.hidden = list.length === 0;
  } catch {
    waiting.hidden = true;
  }
}

async function today() {
  let page;
  try {
    page = await get("today");
  } catch (problem) {
    failed("Today", problem);
    return;
  }
  const cards = page.cards.map(card);
  screen(
    page.greeting || "Today",
    page.summary ? h("p", { class: "lead" }, page.summary) : null,
    cards.length ? h("ul", { class: "cards" }, cards) : h("p", { class: "muted" }, "Nothing here yet."),
    button("Refresh", today, { class: "quiet" }),
  );
}

function card(item) {
  const actions = (item.actions || []).map((action) => {
    if (action.kind === "approve") return h("a", { href: `#approvals/${encodeURIComponent(action.target)}`, class: "action" }, action.label);
    if (action.kind === "link") return safeLink(action.target, action.label);
    if (action.kind === "server" && canWrite()) {
      return button(action.label, (event) => busy(event.currentTarget, async () => {
        await post(`cards/${encodeURIComponent(item.id)}/actions/${encodeURIComponent(action.id)}`);
        await today();
      }, say));
    }
    return null;
  });
  if (item.proposal_id && !(item.actions || []).some((action) => action.kind === "approve")) {
    actions.push(h("a", { href: `#approvals/${encodeURIComponent(item.proposal_id)}`, class: "action" }, "Review"));
  }
  return h(
    "li", { class: "card" },
    h("p", { class: "tag" }, item.tag),
    h("h2", {}, item.title),
    item.body ? h("p", { class: "body" }, item.body) : null,
    actions.some(Boolean) ? h("div", { class: "actions" }, actions) : null,
  );
}

// --- chat ---

async function chat() {
  let messages;
  try {
    messages = await get("chat/messages?limit=50");
  } catch (problem) {
    failed("Chat", problem);
    return;
  }
  const list = h("ol", { class: "messages", "aria-live": "polite" }, messages.map(message));
  if (!canWrite()) {
    screen("Chat", list, h("p", { class: "muted" }, "This browser can only look."));
    list.lastElementChild?.scrollIntoView({ block: "end" });
    return;
  }
  const field = h("textarea", { id: "say", rows: "2", required: true, "aria-label": "Message" });
  const sendButton = h("button", { type: "submit" }, "Send");
  const form = h("form", { class: "composer" }, field, sendButton);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (sendButton.disabled) return; // one message at a time: the next one waits in the box
    const text = field.value.trim();
    if (!text) return;
    const mine = message({ role: "you", text });
    const reply = message({ role: "june", text: "" });
    const body = reply.querySelector(".text");
    let started = false;
    busy(sendButton, async () => {
      list.append(mine, reply);
      field.value = "";
      try {
        for await (const { event: name, data } of events("chat/messages", { text })) {
          started = true;
          if (name === "delta") body.textContent += data.text || "";
          else if (name === "proposal") reply.append(h("a", { href: `#approvals/${encodeURIComponent(data.id)}`, class: "action" }, data.title || "Review"));
          else if (name === "done") body.textContent = data.text || body.textContent;
          else if (name === "error") throw new Error(data.message || "June couldn't answer.");
          reply.scrollIntoView({ block: "end" });
        }
      } catch (problem) {
        if (!started) {
          // June never got it: take it off the screen and give the words back.
          mine.remove();
          reply.remove();
          if (!field.value) field.value = text;
        }
        throw problem;
      }
    }, say);
  });
  field.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  screen("Chat", list, form);
  list.lastElementChild?.scrollIntoView({ block: "end" });
  field.focus();
}

function message(item) {
  const who = item.role === "you" ? "You" : "June";
  const proposals = (item.proposals || []).map((proposal) =>
    h("a", { href: `#approvals/${encodeURIComponent(proposal.id)}`, class: "action" }, proposal.title));
  return h(
    "li", { class: `message ${item.role === "you" ? "mine" : "theirs"}` },
    h("p", { class: "who" }, who),
    h("p", { class: "text" }, item.text || ""),
    proposals,
  );
}

// --- approvals ---

async function approvals() {
  await refreshMe(); // so Approve is usable as soon as the phone has let this browser in, without a visit to Devices
  let list;
  try {
    list = await get("proposals?status=waiting");
  } catch (problem) {
    failed("Approvals", problem);
    return;
  }
  const focus = decodeURIComponent(location.hash.split("/")[1] || "");
  if (focus && !list.some((item) => item.id === focus)) {
    try {
      list.unshift(await get(`proposals/${encodeURIComponent(focus)}`));
    } catch {
      // gone: show the rest
    }
  }
  screen(
    "Approvals",
    list.length ? h("ul", { class: "cards" }, list.map(proposalCard)) : h("p", { class: "muted" }, "Nothing is waiting for you."),
  );
  if (focus) document.getElementById(`p-${focus}`)?.scrollIntoView({ block: "start" });
}

const STATUS = { approved: "Approved", denied: "Denied", done: "Done", failed: "Failed", expired: "Expired" };

// The gate's kinds, in plain words. A kind not listed here is shown as it is.
const KINDS = {
  purchase: "Buy", payment: "Pay", "browser.checkout": "Check out", "mail.send": "Send email", "message.send": "Send message",
  "browser.signin": "Sign in", "browser.type": "Type on a site", "browser.submit": "Submit a form", "command.run": "Run a command",
  "mcp.call": "Use a connector", "mcp.connect": "Add a connector", "device.add": "Add a device", "policy.change": "Change a setting",
  "calendar.write": "Add to calendar", "reminder.write": "Add a reminder", booking: "Book",
};

function proposalCard(proposal) {
  const intent = proposal.intent || {};
  const facts = [
    ["What", KINDS[intent.kind] || intent.kind],
    ["For", intent.target],
    ["Site", intent.origin],
    ["Amount", intent.amount ? `${intent.amount} ${intent.currency || ""}`.trim() : null],
    ...(proposal.details || []).map((detail) => [detail.label, detail.value]),
    ["Expires", proposal.expires_at ? when(proposal.expires_at) : null],
  ].filter(([, value]) => value);
  const list = h("dl", { class: "facts" }, facts.map(([label, value]) => [h("dt", {}, label), h("dd", {}, value)]));
  const content = h("pre", { class: "content", id: `c-${proposal.id}`, hidden: true, tabindex: "0", "aria-label": "Details" });
  const item = h("li", { class: "card", id: `p-${proposal.id}` });
  const status = h("p", { class: "status", role: "status" }, STATUS[proposal.status] || "");
  const actions = h("div", { class: "actions" });
  if (proposal.status === "waiting") {
    const review = button("Show details", (event) => {
      const control = event.currentTarget;
      busy(control, async () => {
        if (!content.hidden) {
          content.hidden = true;
          control.textContent = "Show details";
          control.setAttribute("aria-expanded", "false");
          return;
        }
        content.textContent = await checkedContent(proposal);
        content.hidden = false;
        control.textContent = "Hide details";
        control.setAttribute("aria-expanded", "true");
      }, say);
    }, { "aria-expanded": "false", "aria-controls": `c-${proposal.id}` });
    if (canWrite()) {
      // A look-only browser reads the details too, but never approves or denies.
      const canApprove = Boolean(me && me.can_approve);
      const approveButton = button("Approve", (event) => busy(event.currentTarget, async () => {
        const done = await approve(proposal);
        replaceCard(item, done);
      }, say), { class: "primary", disabled: !canApprove });
      const denyButton = button("Deny", (event) => busy(event.currentTarget, async () => {
        const done = await post(`proposals/${encodeURIComponent(proposal.id)}`, { decision: "deny", revision: proposal.revision });
        replaceCard(item, done);
      }, say));
      actions.append(approveButton, denyButton);
    }
    actions.append(review);
  }
  item.append(
    h("p", { class: "tag" }, proposal.tier === "auth" ? "Needs your fingerprint, face or PIN" : "Approval"),
    h("h2", {}, proposal.title),
    h("p", { class: "body" }, proposal.summary),
    list,
    status,
    content,
    actions,
  );
  if (proposal.result) item.append(h("p", { class: "muted" }, proposal.result));
  return item;
}

function replaceCard(item, proposal) {
  const fresh = proposalCard(proposal);
  item.replaceWith(fresh);
  fresh.querySelector(".status")?.focus?.();
  say(STATUS[proposal.status] || "Saved.");
  countWaiting();
  if (proposal.status === "approved") setTimeout(() => refreshCard(proposal.id), 1500);
}

async function refreshCard(id) {
  const item = document.getElementById(`p-${id}`);
  if (!item) return;
  try {
    item.replaceWith(proposalCard(await get(`proposals/${encodeURIComponent(id)}`)));
  } catch {
    // keep what is shown
  }
}

// The full content the intent's digest covers, checked against it.
async function checkedContent(proposal) {
  const raw = await bytes(`proposals/${encodeURIComponent(proposal.id)}/content`);
  const found = passkey.hex(await passkey.sha256(raw));
  if (!proposal.intent || found !== proposal.intent.digest) throw new Error("This proposal changed. Reload to see it again.");
  return new TextDecoder().decode(raw);
}

async function approve(proposal) {
  // Look again, so what is signed is what the server has now.
  const current = await get(`proposals/${encodeURIComponent(proposal.id)}`);
  if (current.revision !== proposal.revision) throw new Error("This proposal changed. Look at it again.");
  await checkedContent(current);
  const tier = current.tier === "auth" ? "auth" : "tap";
  const challenge = await passkey.approvalChallenge(current.intent);
  const assertion = await passkey.assert(challenge, {
    rpId: location.hostname, userVerification: tier === "auth" ? "required" : "preferred",
  });
  return post(`proposals/${encodeURIComponent(current.id)}`, {
    decision: "approve", revision: current.revision, grant: "once", signed_with: tier, assertion,
  });
}

// --- devices ---

async function devices() {
  let list;
  try {
    list = await get("devices");
  } catch (problem) {
    failed("Devices", problem);
    return;
  }
  me = list.find((device) => device.this_device) || me;
  showBanner();
  screen("Devices", h("ul", { class: "cards" }, list.map(deviceCard)));
}

function deviceCard(device) {
  const kind = device.client === "web" ? "Browser" : device.scope === "mcp" ? "App" : "Phone";
  const lines = [
    device.scope === "read" ? "Can only look" : device.can_approve ? "Can approve" : device.proposal_id ? "Waiting to be let in" : "Can't approve",
    device.passkey ? `Passkey ${device.passkey.fingerprint.slice(0, 8)}${device.passkey.provider ? ` in ${device.passkey.provider}` : ""}` : null,
    device.last_seen_at ? `Last used ${when(device.last_seen_at)}` : null,
  ].filter(Boolean);
  const remove = device.this_device
    ? button("Unpair this browser", (event) => busy(event.currentTarget, async () => {
      if (!confirm("Unpair this browser? You'll need a new code to pair it again.")) return;
      await del("pair");
      passkey.forgetId();
      signedOut();
    }, say), { class: "danger" })
    : !canWrite() ? null : button("Unpair", (event) => busy(event.currentTarget, async () => {
      if (!confirm(`Unpair ${device.name}?`)) return;
      await del(`devices/${encodeURIComponent(device.id)}`);
      await devices();
    }, say), { class: "danger" });
  return h(
    "li", { class: "card" },
    h("p", { class: "tag" }, device.this_device ? `${kind} · This browser` : kind),
    h("h2", {}, device.name),
    h("p", { class: "body" }, lines.join(" · ")),
    remove ? h("div", { class: "actions" }, remove) : null,
  );
}

// --- start ---

document.getElementById("sign-out").addEventListener("click", (event) => busy(event.currentTarget, async () => {
  await del("web/session");
  signedOut();
  say("Signed out.");
}, say));

window.addEventListener("hashchange", () => {
  if (me) route();
});

// Back in this tab after a while (maybe after letting this browser in on the phone): look again, and if what it can do
// changed while Approvals is open, show it.
document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState !== "visible" || !me) return;
  const could = Boolean(me.can_approve);
  await refreshMe();
  if (me && Boolean(me.can_approve) !== could && location.hash.startsWith("#approvals")) route();
});

start();
