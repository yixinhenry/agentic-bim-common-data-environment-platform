import * as OBC from "@thatopen/components";
import * as OBF from "@thatopen/components-front";
import * as THREE from "three";
import "./style.css";
import { makePlan } from "./generation-plan.js";
import { projectDrawing, colors as serviceColors } from "./generation-model.js";

const params = new URLSearchParams(location.search);
const projectId = Number(params.get("project_id"));
const identity = params.get("identity");
const slots = (params.get("models") || "")
  .split(",")
  .filter(Boolean)
  .map((token) => {
    const separator = token.indexOf(":");
    return { state: token.slice(0, separator), kind: token.slice(separator + 1) };
  });
const status = document.getElementById("status");
const selection = document.getElementById("selection");
const legend = document.getElementById("legend");
const progress = document.getElementById("cde-progress");
const container = document.getElementById("viewer");
const colors = { ARC: "#60a5fa", STR: "#f59e0b", MEP: "#10b981" };
const clashTargets = [params.get("clash_a"), params.get("clash_b")].filter(Boolean).map((value) => {
  const separator = value.indexOf(":");
  return { kind: value.slice(0, separator), globalId: value.slice(separator + 1) };
});

progress.innerHTML = ["WIP", "Shared", "Published", "Archived"]
  .map((state) => `<span class="${state === slots[0]?.state ? "active" : ""}">${state}</span>`)
  .join("");

legend.innerHTML = slots
  .map(
    ({ kind, state }) =>
      `<span><i class="dot" style="background:${colors[kind]}"></i>${kind} · ${state}</span>`,
  )
  .join("");

function firstSelected(map) {
  for (const [modelId, localIds] of Object.entries(map)) {
    for (const localId of localIds) return { modelId, localId: Number(localId) };
  }
  return null;
}

async function hideSpaces(model) {
  const itemsByCategory = await model.getItemsOfCategories([/^IFCSPACE$/i]);
  const spaceIds = Object.values(itemsByCategory).flat();
  if (spaceIds.length) await model.setVisible(spaceIds, false);
}

async function load() {
  if (!projectId || !identity || !slots.length) throw new Error("Missing Viewer parameters");
  const components = new OBC.Components();
  const world = components.get(OBC.Worlds).create();
  world.scene = new OBC.SimpleScene(components);
  world.scene.setup();
  world.renderer = new OBC.SimpleRenderer(components, container);
  world.camera = new OBC.OrthoPerspectiveCamera(components);
  components.init();
  world.scene.three.background = new THREE.Color("#a6b5c5");
  const fragments = components.get(OBC.FragmentsManager);
  fragments.init(new URL("/fragments-worker.mjs", location.origin).href);
  const highlighter = components.get(OBF.Highlighter);
  highlighter.setup({ world });
  highlighter.styles.set("clash", {
    color: new THREE.Color("#ef4444"),
    opacity: 1,
    transparent: false,
  });
  const loaded = [];
  const slotByModelId = new Map();
  for (const { kind, state } of slots) {
    status.textContent = `Loading ${kind} ${state}…`;
    const response = await fetch(
      `/fragment?project_id=${projectId}&kind=${kind}&state=${encodeURIComponent(state)}`,
      { cache: "no-store" },
    );
    if (!response.ok) throw new Error(await response.text());
    const modelId = `${state}-${kind}-${projectId}`;
    const model = await fragments.core.load(await response.arrayBuffer(), {
      modelId,
      camera: world.camera.three,
    });
    model.useCamera(world.camera.three);
    model.object.userData.kind = kind;
    model.object.userData.state = state;
    world.scene.three.add(model.object);
    await hideSpaces(model);
    if (kind === "MEP") {
      for (const [category, color] of [
        [/^IFCDUCT/i, serviceColors.Air],
        [/^IFCPIPE/i, serviceColors.Water],
        [/^IFCCABLE/i, serviceColors.Power],
      ]) {
        const ids = Object.values(await model.getItemsOfCategories([category])).flat();
        if (ids.length) await model.setColor(ids, new THREE.Color(color));
      }
    }
    loaded.push(model);
    slotByModelId.set(modelId, { kind, state });
  }
  const viewControls = document.getElementById("view");
  const layerControls = document.getElementById("layer");
  const canvas = document.getElementById("plan");
  const plan = makePlan(canvas, () => {});
  let planReady = false;
  let activeLayer = loaded.length > 1 ? "both" : slots[0].kind.toLowerCase();
  const fit = async () => {
    if (!canvas.hidden) return plan.reset();
    const box = new THREE.Box3();
    for (const model of loaded) if (model.object.visible) box.union(model.box);
    if (box.isEmpty()) return;
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const width = size.x * 0.85 + size.z * 0.53;
    const height = size.x * 0.38 + size.z * 0.61 + size.y * 0.71;
    const camera = world.camera.three;
    const extent = Math.max(width / camera.aspect, height, 0.1);
    const distance =
      (extent * 0.52) / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) + 0.1 * size.length();
    const eye = new THREE.Vector3(0.38, 0.71, 0.6).normalize().multiplyScalar(distance).add(center);
    await world.camera.controls.setLookAt(...eye.toArray(), ...center.toArray(), false);
  };
  await fit();
  await fragments.core.update(true);
  async function changeView(mode) {
    if (mode === "2d" && !planReady) {
      selection.hidden = false;
      selection.textContent = "Projecting model edges…";
      const response = await fetch("/preview?plan=1", {
        cache: "no-store",
        headers: { Authorization: "Bearer " + location.hash.slice(1) },
      });
      const drawing = await response.json();
      if (!response.ok) throw new Error(drawing.error);
      projectDrawing(drawing);
      drawing.meshes = null;
      plan.setData(drawing);
      planReady = true;
      selection.hidden = true;
    }
    canvas.hidden = mode !== "2d";
    if (!canvas.hidden) {
      plan.resize();
      plan.show(activeLayer, null);
    }
    for (const button of viewControls.children)
      button.setAttribute("aria-pressed", button.dataset.view === mode);
  }
  new ResizeObserver(() => {
    if (!canvas.hidden) plan.resize();
  }).observe(canvas);
  for (const button of viewControls.children) {
    button.disabled = false;
    button.onclick = async () => {
      if (button.getAttribute("aria-pressed") === "true") return;
      for (const b of viewControls.children) b.disabled = true;
      try {
        await changeView(button.dataset.view);
      } catch (error) {
        selection.hidden = false;
        selection.textContent = "Could not change projection. " + error.message;
      } finally {
        for (const b of viewControls.children) b.disabled = false;
      }
    };
  }

  for (const name of ["ARC", "STR", "MEP", "Federated"]) {
    const key = name === "Federated" ? "both" : name.toLowerCase();
    const button = document.createElement("button");
    button.textContent = name;
    button.dataset.layer = key;
    button.setAttribute("aria-pressed", key === activeLayer);
    button.disabled = key === "both" ? loaded.length === 1 : !slots.some((s) => s.kind === name);
    button.onclick = async () => {
      activeLayer = key;
      for (const [index, item] of [...legend.children].entries()) {
        item.hidden = key !== "both" && slots[index].kind !== name;
      }
      if (!canvas.hidden) plan.show(activeLayer, null);
      for (const model of loaded) {
        model.object.visible = key === "both" || model.object.userData.kind === name;
      }
      for (const b of layerControls.children) b.setAttribute("aria-pressed", b === button);
      await fragments.core.update(true);
    };
    if (name !== "STR" || !button.disabled) layerControls.append(button);
  }
  document.getElementById("fit").onclick = fit;
  const clashMap = {};
  for (const target of clashTargets) {
    const modelId = [...slotByModelId].find(([, slot]) => slot.kind === target.kind)?.[0];
    if (!modelId) continue;
    const model = fragments.list.get(modelId);
    if (!model) continue;
    const [localId] = await model.getLocalIdsByGuids([target.globalId]);
    if (localId !== undefined) {
      (clashMap[modelId] ??= new Set()).add(localId);
    }
  }
  if (Object.keys(clashMap).length) {
    await highlighter.highlightByID("clash", clashMap, true, true);
    selection.hidden = false;
    selection.textContent = "Clash elements highlighted";
  }
  world.camera.controls.addEventListener("update", () => void fragments.core.update());
  highlighter.events.select.onHighlight.add(async (map) => {
    const selected = firstSelected(map);
    if (!selected) return;
    const model = fragments.list.get(selected.modelId);
    const { kind, state } = slotByModelId.get(selected.modelId);
    const [globalId] = await model.getGuidsByLocalIds([selected.localId]);
    const payload = { project_id: projectId, identity, kind, state };
    if (globalId) payload.global_id = globalId;
    else payload.step_id = selected.localId;
    const response = await fetch("/selection", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const entity = await response.json();
    selection.hidden = false;
    selection.textContent = response.ok
      ? `${kind} · ${entity.ifc_type} #${entity.step_id}${entity.name ? ` — ${entity.name}` : ""}`
      : "Unable to save the current selection";
  });
  status.textContent = `Loaded ${slots.length} model slot(s)`;
  setTimeout(() => status.remove(), 1800);
}

load().catch((error) => {
  status.textContent = `Viewer failed: ${error.message}`;
  console.error(error);
});
