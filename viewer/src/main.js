import { makeScene } from "./project-scene.js";
import * as THREE from "three";
import "./style.css";
import { $, colors as serviceColors } from "./viewer-toolbar.js";
import { projectView } from "./project-view.js";

const headers = { Authorization: "Bearer " + location.hash.slice(1) };
const params = new URLSearchParams(location.search);
const projectId = Number(params.get("project_id"));
const identity = params.get("identity");
const slots = (params.get("models") || "")
  .split(",")
  .filter(Boolean)
  .map((token) => {
    const separator = token.indexOf(":");
    return { state: token.slice(0, separator), kind: token.slice(separator + 1) };
  })
  .filter((s) => ["ARC", "STR", "MEP"].includes(s.kind));
const selection = $("selection");
const legend = $("legend");
const progress = $("cde-progress");
const container = $("viewer");
const colors = { ARC: "#60a5fa", STR: "#f59e0b", MEP: "#10b981" };
const clashTargets = [params.get("clash_a"), params.get("clash_b")].filter(Boolean).map((value) => {
  const separator = value.indexOf(":");
  return { kind: value.slice(0, separator), globalId: value.slice(separator + 1) };
});

progress.innerHTML = ["WIP", "Shared", "Published", "Archived"]
  .map((state) => `<span class="${state === slots[0]?.state ? "active" : ""}">${state}</span>`)
  .join("");

legend.innerHTML =
  slots
    .map(
      ({ kind }) =>
        `<span data-kind="${kind}"><i class="dot" style="background:${colors[kind]}"></i>${kind}</span>`,
    )
    .join("") + '<small id="count"></small>';

async function hideSpaces(model) {
  const itemsByCategory = await model.getItemsOfCategories([/^IFCSPACE$/i]);
  const spaceIds = Object.values(itemsByCategory).flat();
  model.spaceIds = new Set(spaceIds);
  if (spaceIds.length) await model.setVisible(spaceIds, false);
}

const view = projectView(slots, pick);
const selected = [];
let revision = 0;
let work = Promise.resolve();
function pick(hit, append = false) {
  const ticket = ++revision;
  work = work
    .then(async () => {
      if (ticket !== revision) return;
      // Only restore affected items. The rest of the federation keeps its colors.
      const index = hit ? selected.findIndex((p) => p.model === hit.model && p.id === hit.id) : -1;
      const removed =
        append && hit ? (index === -1 ? [] : selected.splice(index, 1)) : selected.splice(0);
      for (const { model, id } of removed) {
        await model.resetHighlight([id]);
        const color = model.baseColors.get(id);
        if (color) await model.setColor([id], color);
      }
      if (hit && index === -1) {
        selected.push(hit);
        await hit.model.setColor([hit.id], new THREE.Color("#da346a"));
      }
      const current = selected.at(-1);
      view.highlight(current);
      selection.hidden = !current;
      if (current) void saveSelection(current, ticket);
      await scene.update();
    })
    .catch(() => view.message("Unable to select this element."));
}
async function saveSelection({ model, id }, ticket) {
  const { kind, state } = model.object.userData;
  selection.textContent = kind + " · #" + id + " · Loading details…";
  try {
    const [guid] = await model.getGuidsByLocalIds([id]);
    if (ticket !== revision) return;
    const payload = { project_id: projectId, identity, kind, state, step_id: id, global_id: guid };
    const response = await fetch("/selection", {
      method: "POST",
      headers: { ...headers, "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const entity = await response.json();
    if (!response.ok) throw Error();
    if (ticket === revision)
      selection.textContent =
        kind +
        " · " +
        entity.ifc_type +
        " #" +
        entity.step_id +
        (entity.name ? " — " + entity.name : "");
  } catch {
    if (ticket === revision) selection.textContent = "Unable to save the current selection";
  }
}
let scene;
async function load() {
  if (!projectId || !identity || !slots.length) throw new Error("Missing Viewer parameters");
  scene = makeScene(container, pick, view.message);
  const clashes = [];
  for (const { kind, state } of slots) {
    view.message(`Loading ${kind} · ${state}…`, true);
    const response = await fetch(
      `/fragment?project_id=${projectId}&kind=${kind}&state=${encodeURIComponent(state)}`,
      { cache: "no-store", headers },
    );
    if (!response.ok) throw new Error(`Cannot load ${kind}. Check the model or reopen the viewer.`);
    const model = await scene.add(
      await response.arrayBuffer(),
      `${state}-${kind}-${projectId}`,
      kind,
      state,
    );
    await hideSpaces(model);
    model.baseColors = new Map();
    async function colorItems(ids, hex) {
      if (!ids.length) return;
      const color = new THREE.Color(hex);
      for (const id of ids) model.baseColors.set(id, color);
      await model.setColor(ids, color);
    }
    if (kind === "MEP") {
      for (const [category, color] of [
        [/^IFC(DUCT|AIR)/i, serviceColors.Air],
        [/^IFCPIPE/i, serviceColors.Water],
        [/^IFC(CABLE|ELECTRIC|OUTLET)/i, serviceColors.Power],
      ])
        await colorItems(Object.values(await model.getItemsOfCategories([category])).flat(), color);
    }
    const guids = clashTargets.filter((t) => t.kind === kind).map((t) => t.globalId);
    if (guids.length) {
      const items = (await model.getLocalIdsByGuids(guids)).filter((id) => id != null);
      if (items.length) {
        await colorItems(items, "#ef4444");
        clashes.push({ model, items });
      }
    }
  }
  if (clashes.length) {
    selection.hidden = false;
    selection.textContent = "Clash elements highlighted";
  }
  await scene.fit(clashes.length ? clashes : null);
  await scene.update();
  await view.ready(scene);
}
load().catch((error) => {
  view.message("Viewer failed: " + error.message);
  console.error(error);
});
