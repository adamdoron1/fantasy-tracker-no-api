import { withFace } from "./dom.js";
// A sortable table. columns: [{key, label, fmt?, cls?, render?, style?, player?}]; fmt is a name or a function,
// style(row) returns inline CSS for the cell; rowClass(row) a class for the whole row;
// footer {column key: text or node} adds a totals row at the bottom (it stays there when sorting).
// cls: an extra class for the wrapper.
const FORMATS = {
  int: (v) => Math.round(v).toLocaleString(),
  dec1: (v) => v.toFixed(1),
  dec2: (v) => v.toFixed(2),
  pct: (v) => v.toFixed(3).replace(/^0/, ""),
};

function show(value, fmt) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof fmt === "function") return fmt(value);
  if (fmt && typeof value === "number") return FORMATS[fmt](value);
  return String(value);
}

// expand(row): a node shown in a full-width row right under that row (e.g. a clicked row's details), or null.
export function table(rows, columns, { highlight, onRow, rowClass, footer, expand, cls } = {}) {
  const wrap = document.createElement("div");
  wrap.className = cls ? `table-wrap ${cls}` : "table-wrap";
  let sortKey = null;
  let desc = true;

  function draw() {
    const sorted = [...rows];
    if (sortKey) {
      sorted.sort((a, b) => {
        const x = a[sortKey];
        const y = b[sortKey];
        const cmp = typeof x === "number" && typeof y === "number" ? x - y : String(x ?? "").localeCompare(String(y ?? ""));
        return desc ? -cmp : cmp;
      });
    }
    const t = document.createElement("table");
    const head = t.createTHead().insertRow();
    for (const col of columns) {
      const th = document.createElement("th");
      th.textContent = `${col.label ?? col.key}${col.key === sortKey ? (desc ? " ▾" : " ▴") : ""}`;
      th.className = col.cls || "";
      if (col.title) th.title = col.title;
      th.onclick = () => {
        desc = sortKey === col.key ? !desc : true;
        sortKey = col.key;
        draw();
      };
      head.appendChild(th);
    }
    const body = t.createTBody();
    for (const row of sorted) {
      const tr = body.insertRow();
      if (highlight?.(row)) tr.className = "mine";
      // rowClass may give several classes ("a b") or none ("").
      if (rowClass) tr.classList.add(...String(rowClass(row) || "").split(/\s+/).filter(Boolean));
      if (onRow) {
        tr.classList.add("clickable");
        tr.onclick = () => onRow(row);
      }
      for (const col of columns) {
        const td = tr.insertCell();
        let value = col.render ? col.render(row) : show(row[col.key], col.fmt);
        if (col.player && row[col.key]) value = withFace(row[col.key], value);
        if (value instanceof Node) td.appendChild(value);
        else td.textContent = value;
        td.className = col.cls || "";
        if (col.style) td.style.cssText = col.style(row);
      }
      const more = expand?.(row);
      if (more) {
        const td = body.insertRow().insertCell();
        td.colSpan = columns.length;
        td.className = "expanded";
        td.appendChild(more);
      }
    }
    if (footer) {
      const tr = t.createTFoot().insertRow();
      for (const col of columns) {
        const td = tr.insertCell();
        const value = footer[col.key] ?? "";
        if (value instanceof Node) td.appendChild(value);
        else td.textContent = value;
        td.className = col.cls || "";
      }
    }
    wrap.replaceChildren(t);
  }

  draw();
  return wrap;
}
