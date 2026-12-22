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

// A player's name with his photo before it (NBA.com, cached by the backend); the photo hides
// itself if the backend can't identify him. content: what to show after it (default the name).
export function withFace(name, content = name) {
  const img = h("img", { class: "face", src: `/api/headshot?name=${encodeURIComponent(name)}`, alt: "", loading: "lazy" });
  img.onerror = () => img.remove();
  return h("span", { class: "player" }, img, content);
}

// An NBA team's logo before its content (the logo is dropped if it can't be loaded).
export function withLogo(team, content = team) {
  const img = h("img", { class: "team-logo", src: `/api/team-logo?team=${encodeURIComponent(team)}`, alt: "", loading: "lazy" });
  img.onerror = () => img.remove();
  return h("span", { class: "player" }, img, content);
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

// Games over (green, "+3") or under (red, "-2") the league's desired games played by now, in brackets.
export function paceDiff(diff) {
  const n = Math.round(diff);
  return h("span", { class: n >= 0 ? "ok-text" : "error" }, `(${n > 0 ? "+" : ""}${n})`);
}
