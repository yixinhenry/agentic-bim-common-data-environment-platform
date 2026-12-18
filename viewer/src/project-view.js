import { $, makeToolbar } from "./viewer-toolbar.js";
import { makePlan } from "./generation-plan.js";
import {
  indexModel,
  collectLevels,
  defaultLevel,
  PlanCache,
  projectPart,
  planDrawing,
} from "./project-plans.js";

export function projectView(slots, onPick) {
  const canvas = $("plan");
  const plan = makePlan(canvas, undefined, undefined, onPick);
  const cache = new PlanCache();
  const disciplines = slots.map((s) => s.kind.toLowerCase());
  const available = disciplines.length > 1 ? [...disciplines, "both"] : disciplines;
  let layer = available.at(-1),
    view = "3d",
    level = "all",
    lastPlan,
    returnLevel = "all",
    renderedLayer = layer,
    renderedLevel = level;
  let models,
    levels = [],
    fit,
    scene,
    request;
  let queue = Promise.resolve();
  const isolated = new Map();

  function message(text, busy = false) {
    $("status").hidden = !text;
    $("status").textContent = text;
    $("status").setAttribute("aria-busy", busy);
  }
  const update = makeToolbar({
    layers: ["arc", "str", "mep", "both"].filter((d) => d !== "str" || available.includes(d)),
    onView(next) {
      if (next === view && !$("status").hidden) return refresh();
      if (next === view) return;
      view = next;
      if (view === "2d") {
        returnLevel = level;
        if (level === "all") level = lastPlan;
      } else level = returnLevel;
      refresh();
    },
    onLayer(next) {
      if (layer !== next) {
        layer = next;
        refresh();
      }
    },
    onLevel(next) {
      level = next;
      returnLevel = next;
      refresh();
    },
    onFit() {
      if (view === "2d") plan.reset();
      else
        fit?.()
          .then(scene.update)
          .catch((e) => message(e.message));
    },
    onError: message,
  });
  $("fit").disabled = true;
  new ResizeObserver(() => {
    if (!canvas.hidden) plan.resize();
  }).observe(canvas);

  function active(kind) {
    return layer === "both" || layer === kind.toLowerCase();
  }
  function controls() {
    const choices = levels.filter((l) => l.parts.some((p) => active(p.kind)));
    let match = choices.find((l) => l.key === level);
    if (!match) {
      match = view === "2d" ? defaultLevel(choices, lastPlan) : undefined;
      level = match?.key ?? "all";
    }
    const options = choices.map((l) => [l.key, l.label]);
    if (view === "3d" && options.length) options.unshift(["all", "All levels"]);
    update({ view, layer, available, options, selected: level, has2d: !!levels.length });
    return match?.parts.filter((p) => active(p.kind));
  }
  function legend(visible, count) {
    for (const el of $("legend").querySelectorAll("[data-kind]"))
      el.hidden = !visible.includes(el.dataset.kind);
    $("count").textContent = count ? count.toLocaleString("en") + " elements" : "";
  }
  async function showPlan(parts, signal) {
    const drawings = [];
    for (const part of parts) {
      let projected = cache.get(part);
      if (!projected) {
        message("Drawing " + part.kind + "…", true);
        projected = await projectPart(part, signal, (done, total) =>
          message("Drawing " + part.kind + " · " + Math.floor((done * 100) / total) + "%", true),
        );
        signal.throwIfAborted();
        cache.set(part, projected);
      }
      drawings.push(projected);
    }
    const drawing = planDrawing(drawings);
    canvas.hidden = false;
    scene.setActive(false);
    plan.setData(drawing, level === lastPlan);
    lastPlan = level;
    legend(
      drawing.parts.map((p) => p.kind),
      drawing.parts.reduce((n, p) => n + p.elements.size, 0),
    );
  }

  // Serialize visibility changes. A cancelled change may have reached the worker,
  // so record every applied filter before starting the next one.
  async function showModel(parts, signal) {
    const unchanged = renderedLayer === layer && renderedLevel === level;
    renderedLayer = null;
    const visible = [];
    for (const model of models) {
      const kind = model.object.userData.kind;
      const targets = parts?.filter((p) => p.model === model);
      model.object.visible = active(kind) && (!targets || targets.length > 0);
      if (!model.object.visible) continue;
      visible.push(kind);
      if ((isolated.get(model) ?? "all") === level) continue;
      const ids = targets
        ? targets.flatMap((p) => p.items)
        : levels.flatMap((l) => l.parts.filter((p) => p.model === model).flatMap((p) => p.items));
      if (targets) await model.setVisible(undefined, false);
      if (ids.length) await model.setVisible(ids, true);
      isolated.set(model, level);
      signal.throwIfAborted();
    }
    scene.setActive(true);
    if (!unchanged) {
      await fit();
      signal.throwIfAborted();
      await scene.update();
      signal.throwIfAborted();
    }
    // Leave the drawing on screen until the 3D renderer has painted a frame.
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    signal.throwIfAborted();
    canvas.hidden = true;
    renderedLayer = layer;
    renderedLevel = level;
    legend(visible);
  }
  function refresh() {
    request?.abort();
    request = new AbortController();
    const { signal } = request;
    const parts = controls();
    $("fit").disabled = true;
    $("stage").inert = true;
    message(view === "2d" ? "Preparing plan…" : "Updating model…", true);
    queue = queue
      .then(async () => {
        signal.throwIfAborted();
        if (view === "2d") await showPlan(parts, signal);
        else await showModel(parts, signal);
        signal.throwIfAborted();
        message("");
      })
      .catch((e) => {
        if (!signal.aborted) message("Could not display this view. " + e.message);
      })
      .finally(() => {
        if (!signal.aborted) {
          $("stage").inert = false;
          $("fit").disabled = false;
        }
      });
  }

  async function ready(world) {
    scene = world;
    models = world.models;
    fit = () => scene.fit(level === "all" ? null : levels.find((l) => l.key === level)?.parts);
    $("fit").disabled = false;
    controls();
    $("status").textContent = "Loaded " + models.length + " model slot(s)";
    $("status").hidden = true;
    try {
      levels = collectLevels((await Promise.all(models.map(indexModel))).flat());
      controls();
      if (!levels.length) message("No storey geometry available for 2D.");
    } catch {
      message("Storeys unavailable. You can still explore the 3D model.");
    }
  }
  return { ready, message, highlight: plan.highlight };
}
