// Building the page with DOM calls only. Text always goes in as text, never as HTML.

export function h(tag, props = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") element.className = value;
    else if (key === "text") element.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") element.addEventListener(key.slice(2), value);
    else element.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === undefined || child === null || child === false) continue;
    element.append(child instanceof Node ? child : String(child));
  }
  return element;
}

export function clear(element) {
  element.replaceChildren();
  return element;
}

// A link June sent: only https pages, and June's own screens. Anything else is shown as plain text.
export function safeLink(target, label) {
  const screens = { "june://today": "#today", "june://chat": "#chat", "june://devices": "#devices" };
  if (screens[target]) return h("a", { href: screens[target] }, label);
  try {
    const url = new URL(target);
    if (url.protocol === "https:") return h("a", { href: url.href, rel: "noopener noreferrer", target: "_blank" }, label);
  } catch {
    // not a URL
  }
  return h("span", {}, label);
}

const TIME = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function when(text) {
  const moment = new Date(text);
  return Number.isNaN(moment.getTime()) ? "" : TIME.format(moment);
}

export function button(label, onclick, props = {}) {
  return h("button", { type: "button", onclick, ...props }, label);
}

// Run an action from a button: disable it while it runs, and say what went wrong.
export async function busy(control, work, say) {
  control.disabled = true;
  control.setAttribute("aria-busy", "true");
  try {
    return await work();
  } catch (problem) {
    say(problem.message || "Something went wrong.", true);
    return undefined;
  } finally {
    control.disabled = false;
    control.removeAttribute("aria-busy");
  }
}
