// Small DOM helpers shared by the views.
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (v !== false && v !== null && v !== undefined) el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) el.append(c);
  return el;
}

export const message = (text, kind = "muted") => h("p", { class: kind }, text);

// Runs an async loader, showing "Loading…" and any error in place.
export async function load(el, loader) {
  el.replaceChildren(message("Loading…"));
  try {
    return await loader();
  } catch (e) {
    el.replaceChildren(message(e.message, "error"));
    return null;
  }
}
