import { layoutOverlay } from "./layout-overlay.js";
import { colors } from "./viewer-toolbar.js";
import { partialPath } from "./generation-motion.js";
export function limits(data) {
  const [l, b, r, t] = data.bounds;
  return { x: (l + r) / 2, y: (b + t) / 2, w: r - l, h: t - b };
}

const axes = { str: "#b45a12", wall: "#243d4c", detail: "#71909d", shaft: "#ae5609" };
export function makePlan(canvas, focus = () => {}, motion, onPick) {
  let selected,
    showFixed = true;
  const ctx = canvas.getContext("2d");
  let data, extent, width, height, scale, pan, zoom, start, layout, paths, live;

  function xy([x, y]) {
    return [
      width / 2 + pan.x + (x - extent.x) * scale,
      height / 2 + pan.y - (y - extent.y) * scale,
    ];
  }
  function reset() {
    if (data) extent = limits(data);
    zoom = 1;
    pan = { x: 0, y: 0 };
    resize();
  }
  function resize() {
    if (!data || !canvas.clientWidth) return;
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    const dpr = Math.min(2, devicePixelRatio);
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }
  function setData(source, keepCamera = false) {
    const lastExtent = extent;
    data = source;
    extent = limits(data);
    paths = new Map();
    for (const [x, y, u, v, k] of data.lines) {
      if (!paths.has(k)) paths.set(k, new Path2D());
      const path = paths.get(k);
      path.moveTo(x, y);
      path.lineTo(u, v);
    }

    live = null;
    layout = "arc";
    if (keepCamera && lastExtent) {
      extent = lastExtent;
      draw();
    } else reset();
  }
  function services() {
    for (const [i, run] of live.routes.entries()) {
      const { system, width, role } = run;
      const t = motion.progress("routes", i);
      if (!t) continue;
      const path = partialPath(run.path, t);
      ctx.strokeStyle = ctx.fillStyle = colors[system];
      ctx.lineJoin = ctx.lineCap = "round";
      ctx.lineWidth = Math.max(role === "branch" ? 1.65 : 2.4, width * scale);
      ctx.beginPath();
      ctx.moveTo(...xy(path[0]));
      for (const p of path.slice(1)) ctx.lineTo(...xy(p));
      ctx.stroke();
      if (path.length === 1 || t < 1) {
        const [x, y] = xy(path.at(-1));
        const r =
          path.length === 1 ? Math.max(role === "riser" ? 4 : 2.8, scale * width * 0.5) * t : 3;
        ctx.strokeStyle = "#fff";
        ctx.lineWidth = 1;
        ctx.beginPath();
        if (role === "riser") ctx.rect(x - r, y - r, 2 * r, 2 * r);
        else ctx.arc(x, y, r, 0, 2 * Math.PI);
        ctx.fill();
        ctx.stroke();
        if (t < 1) motion.tips.set(system, path.at(-1));
      }
    }
    for (const hit of [...(live.step?.hits ?? []), ...Object.values(live.rejected ?? {}).flat()]) {
      const [x, y] = xy(hit.at);
      ctx.fillStyle = "#df364c26";
      ctx.beginPath();
      ctx.arc(x, y, 8, 0, 2 * Math.PI);
      ctx.fill();
      ctx.fillStyle = "#df364c";
      ctx.beginPath();
      ctx.arc(x, y, 3.4, 0, 2 * Math.PI);
      ctx.fill();
    }
  }
  function markTerminals() {
    ctx.font = "600 10px system-ui";
    ctx.textAlign = "center";
    for (const [id, point] of Object.entries(data.points)) {
      if (!/^(WS|EPS|VD)\d+$/.test(id)) continue;
      const [x, y] = xy(point);
      const ink = id.startsWith("WS")
        ? colors.Water
        : id.startsWith("VD")
          ? colors.Air
          : colors.Power;
      ctx.fillStyle = ink;
      ctx.fillRect(x - 3, y - 3, 6, 6);
      const dir = point[1] >= 0 ? -1 : 1;
      const yy = y + 3 + dir * (id.startsWith("EPS") ? 26 : 12);
      ctx.lineWidth = 3;
      ctx.strokeStyle = "#f6f9fb";
      ctx.strokeText(id, x, yy);
      ctx.fillText(id, x, yy);
    }
    ctx.textAlign = "left";
  }
  function draw() {
    if (!data || !width || canvas.hidden) return;
    scale =
      zoom *
      Math.min((width - 55) / Math.max(0.01, extent.w), (height - 77) / Math.max(0.01, extent.h));
    ctx.clearRect(0, 0, width, height);
    ctx.save();
    ctx.translate(...xy([0, 0]));
    ctx.scale(scale, -scale);
    if (layout !== "mep") {
      for (const [rings, fill] of [
        [live?.slabProfile || data.slab, "#ebf2f5"],
        ...data.walls.map((w) => [w, "#294454"]),
      ]) {
        if (!rings) continue;
        ctx.beginPath();
        for (const ring of rings) {
          ctx.moveTo(...ring[0]);
          for (let j = 1; j < ring.length; j++) ctx.lineTo(...ring[j]);
          ctx.closePath();
        }
        ctx.fillStyle = fill;
        ctx.fill("evenodd");
      }
    }
    for (const part of data.parts ?? []) {
      for (const [k, path] of part.paths) {
        ctx.strokeStyle = axes[k] || k;
        ctx.lineWidth = (part.kind === "MEP" ? 1.65 : 1) / scale;
        ctx.stroke(path);
      }
    }
    if (selected) {
      const item = data.parts
        ?.find((p) => p.model === selected.model && p.elements.has(selected.id))
        ?.elements.get(selected.id);
      if (item) {
        ctx.strokeStyle = "#da346a";
        ctx.lineWidth = 3 / scale;
        ctx.stroke(item.path);
      }
    }
    for (const [k, path] of paths) {
      const service = k.startsWith("#");
      const discipline = service ? "mep" : k === "str" ? "str" : "arc";
      if (layout !== "both" && discipline !== layout) continue;
      ctx.strokeStyle = axes[k] || k;
      ctx.lineWidth = (service ? 1.45 : k === "detail" ? 0.65 : 1) / scale;
      ctx.stroke(path);
    }
    ctx.restore();
    if (layout !== "mep") {
      for (const [x, y, text, h] of data.texts) {
        if (data.layout && (/^[NESW]\d\d$/.test(text) || /BED$/.test(text))) continue;
        if (h * scale < 5 && !/^[NESW]\d\d$/.test(text)) continue;
        ctx.fillStyle = "#203b4f";
        ctx.font = "600 " + Math.max(8, Math.min(30, scale * h * 1.23)) + "px system-ui";
        ctx.fillText(text, ...xy([x, y]));
      }
    }
    if (layout !== "mep" && (!live || live.mode === "layout"))
      layoutOverlay(ctx, xy, scale, data, showFixed);
    if (live?.routes.length && layout !== "arc") {
      services();
      if (layout === "mep") markTerminals();
    }
    focus(xy, ctx);
  }
  canvas.addEventListener(
    "wheel",
    (e) => {
      if (!data) return;
      e.preventDefault();
      const next = Math.max(0.4, Math.min(30, zoom * Math.exp(-e.deltaY * 0.0014)));
      pan.x += (e.offsetX - width / 2 - pan.x) * (1 - next / zoom);
      pan.y += (e.offsetY - height / 2 - pan.y) * (1 - next / zoom);
      zoom = next;
      draw();
    },
    { passive: false },
  );
  canvas.onpointerdown = (e) => {
    if (!data) return;
    canvas.setPointerCapture(e.pointerId);
    start = { x: e.offsetX, y: e.offsetY, dx: pan.x, dy: pan.y };
  };
  canvas.onpointermove = (e) => {
    if (!start) return;
    pan.x = start.dx + e.offsetX - start.x;
    pan.y = start.dy + e.offsetY - start.y;
    draw();
  };
  canvas.onpointercancel = () => {
    start = null;
  };
  canvas.onpointerup = (e) => {
    const pick =
      onPick && start && data?.parts && Math.hypot(e.offsetX - start.x, e.offsetY - start.y) < 4;
    start = null;
    if (!pick) return;
    const x = (e.offsetX - width / 2 - pan.x) / scale + extent.x;
    const y = (height / 2 + pan.y - e.offsetY) / scale + extent.y;
    ctx.save();
    ctx.resetTransform();
    let hit;
    // Probe visible linework only. Prefer the closest edge on the topmost layer.
    for (const pixels of [2, 5]) {
      const pad = pixels / scale;
      ctx.lineWidth = 2 * pad;
      for (let i = data.parts.length - 1; i >= 0 && !hit; i--) {
        const part = data.parts[i];
        for (const item of part.elements.values()) {
          const [l, b, r, t] = item.bounds;
          if (x < l - pad || x > r + pad || y < b - pad || y > t + pad) continue;
          if (ctx.isPointInStroke(item.path, x, y)) {
            hit = { model: part.model, id: item.id };
            break;
          }
        }
      }
      if (hit) break;
    }
    ctx.restore();
    if (hit) onPick(hit);
  };
  return {
    setData,
    toggleFixed(enabled) {
      showFixed = enabled;
      draw();
    },
    reset,
    resize,
    highlight(hit) {
      selected = hit;
      draw();
    },
    show(layer, job) {
      layout = layer;
      live = job;
      draw();
    },
  };
}
