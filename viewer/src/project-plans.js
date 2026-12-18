import { BufferAttribute, BufferGeometry, EdgesGeometry, Matrix4 } from "three";
import { colors } from "./viewer-toolbar.js";

// Fragments may group each category under a node with a null localId.
// Keep ids local to each discipline: different IFC files can reuse STEP ids.
export async function indexModel(model) {
  const [ids, root] = await Promise.all([
    model.getItemsIdsWithGeometry(),
    model.getSpatialStructure(),
  ]);
  const remaining = new Set(ids);
  const storeys = new Map(),
    unassigned = [],
    categories = new Map();
  function walk(node, parent, category) {
    if (!node) return;
    const type = node.category || category;
    const id = node.localId;
    if (id != null) {
      if (type === "IFCBUILDINGSTOREY") {
        if (!storeys.has(id)) storeys.set(id, []);
        parent = storeys.get(id);
      }
      if (remaining.delete(id) && type !== "IFCSPACE" && type !== "IFCOPENINGELEMENT") {
        (parent || unassigned).push(id);
        categories.set(id, type);
      }
    }
    for (const child of node.children || []) walk(child, parent, type);
  }
  walk(root, null, null);
  // getItemsData([]) retrieves every entity. Never issue an empty query.
  const data = storeys.size
    ? await model.getItemsData([...storeys.keys()], {
        attributesDefault: false,
        attributes: ["Name", "Elevation"],
      })
    : [];
  const meta = new Map(data.map((s) => [s._localId?.value, s]));
  const parts = [];
  const kind = model.object.userData.kind;
  for (const [localId, items] of storeys) {
    if (!items.length) continue;
    const info = meta.get(localId);
    const elevation = info?.Elevation?.value;
    const height = Number.isFinite(elevation) ? elevation : null;
    const label = String(info?.Name?.value || "").trim() || "Level " + (parts.length + 1);
    const key =
      height === null ? "name:" + label.toLowerCase() : "elevation:" + Math.round(height * 1000);
    parts.push({ key, label, height, model, kind, items, categories });
  }
  for (const id of remaining) if (!model.spaceIds?.has(id)) unassigned.push(id);
  if (unassigned.length)
    parts.push({
      key: "unassigned",
      label: "Unassigned",
      height: null,
      model,
      kind,
      items: unassigned,
      categories,
    });
  return parts;
}

export function collectLevels(parts) {
  const grouped = new Map();
  for (const part of parts) {
    const { key, label, height } = part;
    if (!grouped.has(key)) grouped.set(key, { key, label, height, parts: [] });
    grouped.get(key).parts.push(part);
  }
  const list = [...grouped.values()];
  list.sort(
    (a, b) =>
      (a.key === "unassigned") - (b.key === "unassigned") ||
      (a.height ?? Infinity) - (b.height ?? Infinity),
  );
  for (const l of list) {
    if (l.height != null) l.label += " · " + Number(l.height.toFixed(3)) + " m";
  }
  return list;
}

export function defaultLevel(levels, preferred) {
  return (
    levels.find((l) => l.key === preferred) ??
    levels.find((l) => l.height != null && l.height >= 0) ??
    levels[0]
  );
}

// Bounded, per-viewer memory. Keys belong to the loaded fragment revision.
// A different role, model or revision gets a new iframe and an empty cache.
export class PlanCache {
  constructor(limit = 6, budget = 480000) {
    this.limit = limit;
    this.budget = budget;
    this.count = 0;
    this.entries = new Map();
  }
  get(key) {
    const found = this.entries.get(key);
    if (found) {
      this.entries.delete(key);
      this.entries.set(key, found);
    }
    return found;
  }
  set(key, plan) {
    this.count -= this.entries.get(key)?.edges ?? 0;
    this.entries.delete(key);
    if (plan.edges > this.budget) return;
    this.entries.set(key, plan);
    this.count += plan.edges;
    while (this.entries.size > this.limit || this.count > this.budget) {
      const oldest = this.entries.keys().next().value;
      this.count -= this.entries.get(oldest).edges;
      this.entries.delete(oldest);
    }
  }
}

function ink(kind, type) {
  if (kind === "ARC") return "wall";
  if (kind === "STR") return "str";
  if (/^IFC(DUCT|AIR)/.test(type)) return colors.Air;
  if (/^IFC(CABLE|ELECTRIC|OUTLET)/.test(type)) return colors.Power;
  return colors.Water;
}

function sharpEdges(piece) {
  const shape = new BufferGeometry();
  shape.setAttribute("position", new BufferAttribute(piece.positions, 3));
  if (piece.indices?.length) shape.setIndex(new BufferAttribute(piece.indices, 1));
  const lines = new EdgesGeometry(shape, 24);
  const coords = lines.attributes.position.array;
  lines.dispose();
  shape.dispose();
  return coords;
}

export function projectedEdges(coords, matrix, emit) {
  const m = matrix.elements;
  // web-ifc uses Y up. Project onto the same X/-Z world plane for all models.
  for (let i = 0; i < coords.length; i += 6) {
    const x = coords[i],
      y = coords[i + 1],
      z = coords[i + 2];
    const u = coords[i + 3],
      v = coords[i + 4],
      w = coords[i + 5];
    const left = m[0] * x + m[4] * y + m[8] * z + m[12];
    const top = -(m[2] * x + m[6] * y + m[10] * z + m[14]);
    const right = m[0] * u + m[4] * v + m[8] * w + m[12];
    const bottom = -(m[2] * u + m[6] * v + m[10] * w + m[14]);
    if (Math.abs(right - left) + Math.abs(bottom - top) > 1e-6) emit(left, top, right, bottom);
  }
}

export async function projectPart(part, signal, progress) {
  const { model, kind, items, categories } = part;
  const paths = new Map(),
    elements = new Map(),
    templates = new Map();
  let size = 0,
    edges = 0,
    last = performance.now();
  const bounds = [Infinity, Infinity, -Infinity, -Infinity];
  const matrix = new Matrix4();
  function extend(obj, x, y, u, v) {
    obj[0] = Math.min(obj[0], x, u);
    obj[1] = Math.min(obj[1], y, v);
    obj[2] = Math.max(obj[2], x, u);
    obj[3] = Math.max(obj[3], y, v);
  }
  const batch = 64;
  for (let start = 0; start < items.length; start += batch) {
    signal.throwIfAborted();
    const ids = items.slice(start, start + batch);
    const groups = await model.getItemsGeometry(ids);
    signal.throwIfAborted();
    for (let j = 0; j < groups.length; j++) {
      for (const mesh of groups[j]) {
        if (!mesh.positions?.length) continue;
        const id = mesh.localId ?? ids[j];
        const rep = mesh.representationId;
        let coords = templates.get(rep);
        if (!coords) {
          coords = sharpEdges(mesh);
          if (rep != null && size + coords.byteLength < 8 * 1024 * 1024) {
            templates.set(rep, coords);
            size += coords.byteLength;
          }
        }
        if (!elements.has(id))
          elements.set(id, {
            id,
            path: new Path2D(),
            bounds: [Infinity, Infinity, -Infinity, -Infinity],
          });
        const element = elements.get(id);
        matrix.multiplyMatrices(model.object.matrixWorld, mesh.transform);
        projectedEdges(coords, matrix, (x, y, u, v) => {
          element.path.moveTo(x, y);
          element.path.lineTo(u, v);
          extend(element.bounds, x, y, u, v);
          edges++;
        });
        if (performance.now() - last > 25) {
          progress(Math.min(start + j, items.length), items.length);
          await new Promise(requestAnimationFrame);
          signal.throwIfAborted();
          last = performance.now();
        }
      }
    }
  }
  for (const item of elements.values()) {
    if (!Number.isFinite(item.bounds[0])) continue;
    extend(bounds, ...item.bounds);
    const style = ink(kind, categories.get(item.id));
    if (!paths.has(style)) paths.set(style, new Path2D());
    paths.get(style).addPath(item.path);
  }
  return { model, kind, paths, elements, bounds, edges };
}

export function planDrawing(plans) {
  const visible = plans.filter((part) => part.edges);
  if (!visible.length)
    throw new Error("No visible edges on this level. Choose another level or 3D.");
  const bounds = [0, 1, 2, 3].map((i) =>
    (i < 2 ? Math.min : Math.max)(...visible.map((p) => p.bounds[i])),
  );
  return { bounds, parts: visible, lines: [], texts: [], walls: [] };
}
