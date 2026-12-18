import "./generation.css";
import { $, makeToolbar, colors } from "./viewer-toolbar.js";
import { makePlan } from "./generation-plan.js";

import { makeMotion } from "./generation-motion.js";
const motion = makeMotion();
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const token = location.hash.slice(1);
let viewCommand = 0;
let version = 0,
  revision = -1,
  data,
  live,
  engine,
  model,
  modelSource;
let layer = "arc",
  view = "2d",
  level = 0,
  followView = true,
  followLayers = true,
  webglFailed = false;
const ink = (name) =>
  colors[name] ||
  { "ARC 1": "#2452c4", "ARC 2": "#7353bd", Coordination: "#c13849" }[name] ||
  "#365873";
const active = () => Object.entries(live?.agents || {}).filter(([, info]) => info.state !== "done");
const pointers = new Map();
function focus(project, ctx) {
  const shown = new Set();
  const occupied = [];
  const visible = new Map(active());
  for (const [name, point] of motion.tips) {
    if (!visible.has(name)) visible.set(name, { focus: [point[0], point[1], point[0], point[1]] });
  }
  for (const [name, info] of visible) {
    if (!info.focus || name === "IFC") continue;
    if (
      (layer === "mep" && name.startsWith("ARC")) ||
      (layer === "arc" && colors[name] && live.routes.length)
    )
      continue;
    const [l, b, r, t] = info.focus;
    const tip = motion.tips.get(name);
    const pt = tip ?? (ctx ? [r, b] : [(l + r) / 2, (b + t) / 2]);
    const [x, y] = project(pt);
    if (ctx && r > l && t > b) {
      const [left, top] = project([l, t]);
      const [right, bottom] = project([r, b]);
      ctx.save();
      ctx.strokeStyle = ink(name);
      ctx.fillStyle = ink(name) + "0c";
      ctx.setLineDash([4, 3]);
      ctx.fillRect(left, top, right - left, bottom - top);
      ctx.strokeRect(left, top, right - left, bottom - top);
      ctx.restore();
    }
    let el = pointers.get(name);
    if (!el) {
      el = document.createElement("div");
      el.className = "pointer";
      el.innerHTML =
        '<svg viewBox="0 0 20 22"><path d="M2 2 18 12 10 13 6 20Z"/></svg><span></span>';
      el.style.setProperty("--ink", ink(name));
      $("agents").append(el);
      pointers.set(name, el);
    }
    el.classList.toggle("drawing", motion.tips.has(name));
    el.hidden = false;
    shown.add(name);
    el.style.transform = "translate(" + x + "px," + y + "px)";
    const dx = x > $("stage").clientWidth - 115 ? -114 : 0;
    const row = y > $("stage").clientHeight - 90 ? -1 : 1;
    let dy = row < 0 ? -52 : 0;
    while (occupied.some(([u, v]) => Math.abs(x + dx - u) < 105 && Math.abs(y + dy - v) < 25))
      dy += row * 27;
    occupied.push([x + dx, y + dy]);
    el.lastElementChild.style.transform = "translate(" + dx + "px," + dy + "px)";
    el.lastElementChild.textContent = name;
  }
  for (const [key, el] of pointers) el.hidden = !shown.has(key);
}
const toolbar = makeToolbar({
  layers: ["arc", "mep", "both"],
  onView(next) {
    followView = false;
    switchView(next);
    update();
  },
  onLayer(next) {
    followLayers = false;
    layer = next;
    update();
  },
  onLevel(id) {
    level = Number(id);
    update();
  },
  onFit() {
    if (view === "2d") plan.reset();
    else model?.fit();
  },
  onError(message) {
    status(message);
  },
});
const plan = makePlan($("plan"), focus, motion);
const fixedButton = document.createElement("button");
fixedButton.id = "fixed";
fixedButton.textContent = "Structure";
fixedButton.hidden = true;
fixedButton.setAttribute("aria-pressed", "true");
fixedButton.onclick = () => {
  const enabled = fixedButton.getAttribute("aria-pressed") !== "true";
  fixedButton.setAttribute("aria-pressed", String(enabled));
  plan.toggleFixed(enabled);
};
document.querySelector("header .tools").before(fixedButton);
async function request(extra = "", post = false) {
  const response = await fetch("/preview?version=" + version + extra, {
    method: post ? "POST" : "GET",
    cache: "no-store",
    headers: { Authorization: "Bearer " + token },
  });
  if (!response.ok) {
    const error = new Error((await response.json()).error || "Unable to refresh the viewer.");
    error.closed = response.status === 404;
    throw error;
  }
  return response;
}
function status(label, detail = "", state = "") {
  $("phase").dataset.state = state;
  $("phase").textContent = label;
  $("detail").textContent = detail;
}
let loadingModel;
function switchView(next) {
  if (webglFailed) next = "2d";
  view = next;
  $("plan").hidden = next !== "2d";
  $("model").hidden = next !== "3d";
  if (view === "2d") {
    $("loading").hidden = true;
    plan.resize();
    return;
  }
  if (!model) {
    $("loading").textContent = "Preparing 3D…";
    $("loading").hidden = false;
    loadingModel ??= import("./generation-model.js")
      .then(({ makeModel }) => {
        model = makeModel($("model"), focus, motion);
        if (view === "3d") {
          switchView(view);
          update();
        }
      })
      .catch(() => {
        webglFailed = true;
        switchView("2d");
        update();
      });
    return;
  }
  $("loading").hidden = true;
  if (modelSource !== data) {
    model.setData(data);
    modelSource = data;
  } else model.resize();
}
let frame = 0;
function draw() {
  frame = 0;
  motion.begin(performance.now());
  if (view === "2d") plan.show(layer, live);
  else model?.show(layer, live, level);
  if (motion.active()) frame = requestAnimationFrame(draw);
}
function redraw() {
  if (!frame) frame = requestAnimationFrame(draw);
}

function workflow() {
  const track = $("workflow");
  track.hidden = !live?.events.length;
  if (track.hidden) return;
  const phases =
    live.mode === "layout"
      ? [
          ["Structure", /Reading/],
          ["Layout", /Planning|Adjusting|Checking geometry|Reviewing layout/],
          ["Openings", /Checking openings/],
          ["Review", /ready/],
        ]
      : [
          ["Survey", /Mapping|Finding/],
          ["2D routing", /Designing/],
          ["Architecture", /Building IFC/],
          ["3D services", /Placing/],
          ["Clashes", /Checking MEP/],
          ["Review", /Reviewing/],
          ["Levels", /Building upper/],
          ["IFC", /Verifying/],
        ].filter(
          ([name]) =>
            (live.mode === "mep" || ["Architecture", "Review", "Levels", "IFC"].includes(name)) &&
            (name !== "Levels" || live.storeys > 1),
        );
  const index = phases.findIndex(([, re]) => re.test(live.phase));
  const key = live.mode + phases.length + live.state + index;
  if (track.dataset.key === key) return;
  track.dataset.key = key;
  track.replaceChildren(
    ...phases.map(([name], i) => {
      const item = document.createElement("span");
      item.textContent = name;
      if (i < index || live.state === "complete") item.className = "done";
      if (i === index) item.setAttribute("aria-current", "step");
      return item;
    }),
  );
}
function activity() {
  workflow();
  $("activity").hidden = !live?.events.length;
  if ($("activity").hidden) return;
  const cards = active().map(([name, info]) => {
    const item = document.createElement("span");
    item.style.setProperty("--ink", ink(name));
    item.textContent = name + " · " + info.text;
    item.title = info.state === "model" ? "Model request in progress" : info.text;
    item.classList.toggle("thinking", info.state === "model");
    return item;
  });
  $("workers").replaceChildren(...cards);
  if ($("entries").dataset.last === String(live.events.at(-1)?.id)) return;
  $("entries").dataset.last = String(live.events.at(-1)?.id);
  const entries = live.events
    .slice()
    .reverse()
    .map((e) => {
      const item = document.createElement("li");
      item.textContent = e.agent + " · " + (e.state === "model" ? "Model request · " : "") + e.text;
      return item;
    });
  $("entries").replaceChildren(...entries);
  $("history").querySelector("summary").textContent = "Activity (" + entries.length + ")";
}
function update() {
  if (!data) return;
  const complete = live?.state === "complete";
  const has3d = !!(live?.slab || live?.walls.length || live?.placed.length);
  const mep = !!(view === "3d" ? live?.placed.length : live?.routes.length);
  if (followLayers || !mep) layer = mep ? "both" : "arc";
  const editing = live?.mode === "layout";
  const accepted = !!data.layout && (!live || (editing && live.state !== "running"));
  $("json").hidden = !accepted;
  $("export").hidden = !(complete || accepted);
  $("export").textContent =
    "Export " + { arc: "ARC", mep: "MEP", both: "Federated" }[layer] + " IFC";
  if (accepted) $("export").textContent = "Plan IFC";
  $("key").hidden = layer === "arc";
  const start = view === "2d" ? 1 : 0;
  const options = [];
  if (live?.built > 1)
    for (let i = start; i <= live.built; i++) options.push([i, i ? "Level " + i : "All levels"]);
  toolbar({
    view,
    layer,
    available: mep ? ["arc", "mep", "both"] : ["arc"],
    has3d: has3d && !webglFailed,
    options,
    selected: Math.max(start, level),
  });
  redraw();
  activity();
  const fixed = data.structure;
  fixedButton.hidden = !fixed || view !== "2d" || (!!live && !editing);
  $("layout-note").hidden = true;
  if (!fixedButton.hidden) {
    const n = fixed.columns.length,
      m = fixed.cores.length;
    fixedButton.title =
      "Show or hide locked geometry · " +
      (fixed.layers.join(", ") || "No structural layer") +
      " · " +
      fixed.grid.length +
      " grid lines";
    $("stat").textContent =
      n || m || fixed.grid.length
        ? n +
          (fixed.demo ? " demo" : "") +
          " columns · " +
          m +
          (m === 1 ? " core region · " : " core regions · ") +
          fixed.grid.length +
          " grid lines"
        : "No structural annotations";
    if (data.layout?.missing?.length) {
      $("layout-note").textContent = "No linked door · " + data.layout.missing.join(", ");
      $("layout-note").hidden = false;
    }
    if (editing || data.layout) {
      const info = data.layout;
      const summary = [];
      if (live?.layoutRequests) {
        const count = live.layoutRequests + (live.intentRequests || 0);
        summary.push(engine + " · " + count + (count === 1 ? " model call" : " model calls"));
      }
      if (info) {
        const metric = data.ifc_floor ? "Room area SD" : "Zone area SD";
        summary.push(metric + " " + info.previousSpread + " → " + info.spread + " m²");
        const widths =
          info.corridors[0].sides ||
          Object.fromEntries(info.corridors.map((c) => [c.id.at(-1), c.width]));
        summary.push(
          "Clear widths · " +
            Object.entries(widths)
              .map(([s, v]) => s + " " + v)
              .join(" / ") +
            " m",
        );
      }
      status(live?.phase || "Layout study", summary.join("   ·   "), live?.state);
      return;
    }
    if (data.automatic) {
      status("2D plan", "Try “Balance flat areas” or “Enlarge E05 by 3 m²” in chat.");
      return;
    }
  }
  $("stat").textContent = live
    ? engine +
      " · " +
      live.storeys +
      (live.storeys === 1 ? " storey · " : " storeys · ") +
      live.height +
      " m per level"
    : "CAD plan";
  if (!live) {
    status(
      "2D plan",
      engine
        ? "Describe the building and storey count in chat."
        : "Configure DEEPSEEK_API_KEY for live design.",
    );
  } else {
    const detail = [];
    const rejected = Object.values(live.rejected ?? {}).flat().length;
    if (!has3d && live.routes.length) detail.push(live.routes.length + " components");
    if (rejected) detail.push(rejected + " blocked direct paths");
    if (has3d) {
      if (live.walls.length < data.walls.length || !live.routes.length)
        detail.push(live.walls.length + "/" + data.walls.length + " walls");
      if (live.routes.length && !live.step)
        detail.push(live.placed.length + "/" + live.routes.length + " MEP placed");
      if (live.step) detail.push(live.step.hits.length + " MEP clashes per level");
      if (complete && live.routes.length) {
        const count = live.routes.filter((r) => r.role === "terminal").length;
        if (count) detail.unshift(count * live.built + " terminals");
      }
      if (live.storeys > 1)
        detail.push(
          complete ? live.built + " levels" : "Level " + live.built + " of " + live.storeys,
        );
    }
    if (webglFailed) detail.push("Enable WebGL for 3D");
    status(live.phase, detail.join(" · "), live.state);
  }
}
function accept(message) {
  engine = message.model;
  const fresh = message.version !== version;
  if (fresh) {
    motion.reset();
    $("entries").dataset.last = "";
    data = message.scene;
    live = null;
    followView = followLayers = true;
    level = 0;
    layer = "arc";
  }
  if ("live" in message) {
    motion.observe(
      live,
      message.live,
      message.visualize && !reduced.matches && !document.hidden,
      performance.now(),
    );
    live = message.live;
  }
  if (!data) return;
  if (live && live.height !== data.height) {
    data.datum = live.height - (data.height - data.datum);
    data.height = live.height;
  }
  if (!live && !fresh) {
    if (view !== "2d") switchView("2d");
    level = 0;
    layer = "arc";
    followView = followLayers = true;
  }
  if (fresh) {
    $("name").textContent = data.name;
    $("loading").hidden = true;
    switchView("2d");
    plan.setData(data, live?.mode === "layout");
  }
  if (followView && view === "2d" && (live?.slab || live?.walls.length)) switchView("3d");
  const command = message.view;
  if (command && command.id !== viewCommand) {
    viewCommand = command.id;
    followView = false;
    if (command.layer !== "current") {
      followLayers = false;
      layer = command.layer;
    }
    if (command.level) level = command.level;
    else if (command.dimension === "3d") level = 0;
    if (command.dimension !== "current") switchView(command.dimension);
  }
  $("live").textContent = message.status;
  $("live").hidden = !message.status;
  update();
  version = message.version;
  revision = message.revision;
}
async function sync() {
  while (true) {
    try {
      const response = await request("&after=" + revision);
      const msg = await response.json();
      if (msg.revision !== revision) accept(msg);
    } catch (error) {
      if (error.closed) {
        $("workspace").textContent = "Preview closed. Select a drawing to continue.";
        return;
      }
      if (!data) $("loading").textContent = error.message;
      else status("Connection interrupted", "Reconnecting…", "failed");
      revision = -1;
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  }
}
$("json").onclick = () => download("json", $("json"));
$("export").onclick = () => download($("json").hidden ? layer : "plan", $("export"));
async function download(group, button) {
  button.disabled = true;
  try {
    const response = await request("&export=" + group, true);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await response.blob());
    a.download =
      group === "json"
        ? "Layout.json"
        : group === "plan"
          ? "Layout.ifc"
          : "Study-" + group + ".ifc";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 30000);
  } catch (error) {
    status("Export failed", error.message);
  } finally {
    button.disabled = false;
  }
}
new ResizeObserver(() => {
  if (view === "2d") plan.resize();
  else model?.resize();
}).observe($("stage"));
document.addEventListener("visibilitychange", () => {
  if (document.hidden) motion.reset();
  else if (data) redraw();
});
sync();
