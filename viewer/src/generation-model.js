import * as T from "three";
import { mergeGeometries } from "three/examples/jsm/utils/BufferGeometryUtils.js";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";

export const colors = { Air: "#008c7b", Water: "#2563eb", Power: "#d97706" };
export function limits(data) {
  const [l, b, r, t] = data.bounds;
  return { x: (l + r) / 2, y: (b + t) / 2, w: r - l, h: t - b };
}

function colorFor(type) {
  if (/Duct|Air/.test(type)) return colors.Air;
  if (/Cable|Electric|Outlet/.test(type)) return colors.Power;
  return colors.Water;
}

function triangleMesh(part, origin) {
  const g = new T.BufferGeometry();
  const vertices = part.vertices.slice();
  for (let i = 0; i < vertices.length; i += 3) {
    vertices[i] -= origin.x;
    vertices[i + 1] -= origin.y;
    vertices[i + 2] -= origin.z;
  }
  g.setAttribute("position", new T.Float32BufferAttribute(vertices, 3));
  g.setIndex(part.indices);
  g.computeVertexNormals();
  return g;
}

// Extract projected sharp edges once. Hidden disciplines never contribute lines.
export function projectDrawing(data) {
  const origin = { ...limits(data), z: data.zmin };
  for (const part of data.meshes) {
    const g = triangleMesh(part, origin);
    const edges = new T.EdgesGeometry(g, 24);
    const v = edges.attributes.position.array;
    const ink = part.kind === "mep" ? colorFor(part.type) : part.kind === "str" ? "str" : "wall";
    for (let i = 0; i < v.length; i += 6) {
      if (v[i] === v[i + 3] && v[i + 1] === v[i + 4]) continue;
      data.lines.push([
        v[i] + origin.x,
        v[i + 1] + origin.y,
        v[i + 3] + origin.x,
        v[i + 4] + origin.y,
        ink,
      ]);
    }
    g.dispose();
    edges.dispose();
  }
}

export function makeModel(canvas, focus, motion) {
  const renderer = new T.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(2, window.devicePixelRatio));
  const scene = new T.Scene();
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.01, 10000);
  camera.up.set(0, 0, 1);
  const controls = new OrbitControls(camera, canvas);
  controls.maxPolarAngle = Math.PI * 0.495;
  controls.minZoom = 0.25;
  controls.maxZoom = 50;
  controls.zoomToCursor = true;
  const sun = new T.DirectionalLight(0xfff9e6, 2.2);
  sun.position.set(6, -12, 16);
  const sky = new T.HemisphereLight(0xffffff, 0x95afc9, 1.8);
  sky.position.set(0, 0, 2);
  const arc = new T.Group(),
    mep = new T.Group(),
    issues = new T.Group();
  scene.add(sun, sky, arc, mep, issues);
  let autoFit = true,
    preparing = false;
  controls.addEventListener("start", () => {
    autoFit = false;
  });
  const render = () => {
    if (preparing || !base || canvas.hidden) return;
    renderer.render(scene, camera);
    focus(([x, y, z = data.height]) => {
      const p = new T.Vector3(x - base.x, y - base.y, z).project(camera);
      return [((1 + p.x) * canvas.clientWidth) / 2, ((1 - p.y) * canvas.clientHeight) / 2];
    });
  };
  controls.addEventListener("change", render);
  const clear = (group) => {
    group.traverse((item) => {
      if (item.isInstancedMesh) item.dispose();
      item.geometry?.dispose();
      item.material?.dispose();
    });
    group.clear();
  };
  let data,
    extent,
    base,
    span,
    stage,
    walls = [],
    floor = false;
  const routes = [];
  const upper = [];
  let totalHeight = 0,
    selected = 0;
  function solid(geometry, group, color, edgeColor) {
    const mesh = new T.Mesh(
      geometry,
      new T.MeshStandardMaterial({
        color,
        side: T.DoubleSide,
        roughness: 0.85,
        metalness: 0.04,
        flatShading: true,
      }),
    );
    if (edgeColor)
      mesh.add(
        new T.LineSegments(
          new T.EdgesGeometry(geometry, 25),
          new T.LineBasicMaterial({ color: edgeColor, transparent: true, opacity: 0.64 }),
        ),
      );
    group.add(mesh);
    return mesh;
  }
  function slabOrWall(rings, depth, color, border) {
    const points = (ring) => ring.map(([x, y]) => new T.Vector2(x - extent.x, y - extent.y));
    const shape = new T.Shape(points(rings[0]));
    shape.holes = rings.slice(1).map((ring) => new T.Path(points(ring)));
    const g = new T.ExtrudeGeometry(shape, { depth, bevelEnabled: false, steps: 1 });
    return solid(g, arc, color, border);
  }
  function setData(source) {
    if (upper.length) {
      clear(upper[0].a);
      clear(upper[0].m);
    }
    [arc, mep, issues].forEach(clear);
    for (const { a, m } of upper) scene.remove(a, m);
    upper.length = 0;
    selected = 0;
    data = source;
    totalHeight = data.height;
    extent = limits(data);
    base = { ...extent, z: data.zmin || 0 };
    routes.length = 0;
    stage = null;
    fading = null;
    walls.length = 0;
    floor = false;
    if (data.meshes) {
      for (const part of data.meshes) {
        const service = part.kind === "mep";
        solid(
          triangleMesh(part, base),
          service ? mep : arc,
          service ? colorFor(part.type) : "#dae4ec",
          service ? null : "#698195",
        );
      }
    } else {
      // Retain detail lines on the floor plane, including windows, stairs and fixtures.
      const coords = [];
      for (const [x, y, u, v, k] of data.lines) {
        if (k !== "wall") coords.push(x - base.x, y - base.y, 0.02, u - base.x, v - base.y, 0.02);
      }
      const g = new T.BufferGeometry();
      g.setAttribute("position", new T.Float32BufferAttribute(coords, 3));
      arc.add(new T.LineSegments(g, new T.LineBasicMaterial({ color: "#849eaf" })));
    }
    resize();
    fit();
  }
  function resize() {
    if (!data || !canvas.clientWidth) return;
    const w = canvas.clientWidth,
      h = canvas.clientHeight,
      aspect = w / h;
    span = Math.max(extent.h, extent.w, totalHeight, 1);
    const tall =
      Math.max(
        extent.h * 0.88 + extent.w * 0.42 + totalHeight,
        (extent.w * 0.96 + extent.h * 0.44) / aspect,
        totalHeight * 1.45,
        1,
      ) * 0.56;
    Object.assign(camera, {
      left: -tall * aspect,
      right: tall * aspect,
      top: tall,
      bottom: -tall,
      far: Math.max(1000, span * 20),
    });
    camera.updateProjectionMatrix();
    if (
      renderer.domElement.width !== Math.floor(w * renderer.getPixelRatio()) ||
      renderer.domElement.height !== Math.floor(h * renderer.getPixelRatio())
    )
      renderer.setSize(w, h, false);
    render();
  }
  function fit() {
    autoFit = true;
    controls.target.set(0, 0, totalHeight * 0.4);
    const phi = 0.771,
      theta = 0.58;
    camera.position.setFromSphericalCoords(span * 3, phi, theta);
    camera.position.set(camera.position.x, -camera.position.z, camera.position.y);
    camera.zoom = 1;
    camera.updateProjectionMatrix();
    controls.update();
    camera.updateMatrixWorld();
    const [x, y, u, v] = data.bounds;
    const outline = data.slab?.[0] ?? [
      [x, y],
      [u, y],
      [u, v],
      [x, v],
    ];
    const p = new T.Vector3();
    let max = 0;
    for (const [a, b] of outline) {
      for (const z of [-0.18, totalHeight]) {
        p.set(a - base.x, b - base.y, z).project(camera);
        max = Math.max(max, Math.abs(p.x), Math.abs(p.y));
      }
    }
    camera.zoom = 0.88 / Math.max(max, 0.001);
    camera.updateProjectionMatrix();
    render();
  }

  // Batch a verified floor by material once. All higher storeys share these buffers.
  function floorTemplate(group) {
    const buckets = new Map();
    group.updateMatrixWorld(true);
    group.traverse((part) => {
      if (!part.geometry) return;
      const key = part.type + part.material.color.getHexString();
      if (!buckets.has(key))
        buckets.set(key, { material: part.material, lines: part.isLineSegments, parts: [] });
      const copy = part.geometry.index ? part.geometry.toNonIndexed() : part.geometry.clone();
      buckets.get(key).parts.push(copy.applyMatrix4(part.matrixWorld));
    });
    const result = new T.Group();
    for (const { material, lines, parts } of buckets.values()) {
      const geometry = mergeGeometries(parts);
      const mesh = lines ? new T.LineSegments(geometry, material) : new T.Mesh(geometry, material);
      result.add(mesh);
      for (const part of parts) part.dispose();
    }
    return result;
  }

  function placeRun(run) {
    const { path, width, depth, system } = run;
    const pieces = [];
    const block = (length, w, d) =>
      solid(new T.BoxGeometry(length, w, d), mep, colors[system], "#294b64");
    if (path.length === 1) {
      const part = block(width, width, depth);
      part.position.set(path[0][0] - base.x, path[0][1] - base.y, 0);
      return { run, part };
    }
    let distance = 0;
    for (let i = 1; i < path.length; i++) {
      const [x, y] = path[i - 1],
        [u, v] = path[i];
      const length = Math.hypot(u - x, v - y);
      const item = block(length + width, width, depth);
      item.rotation.z = Math.atan2(v - y, u - x);
      pieces.push({ item, x, y, dx: u - x, dy: v - y, length, start: distance });
      distance += length;
    }
    const joint = run.join ? block(width, width, 1) : null;
    if (joint) joint.position.set(path[0][0] - base.x, path[0][1] - base.y, 0);
    return { run, pieces, distance, joint };
  }

  function moveRun(record, index, levels, finalize) {
    const { run, part, pieces, distance, joint } = record;
    const key = run.circuit || run.system;
    const t = finalize ? 1 : motion.progress("placed", index);
    const z = finalize ? levels[key] : motion.elevation(key, levels?.[key] ?? data.datum);
    if (part) {
      part.visible = t > 0;
      if (run.role === "riser") {
        part.scale.z = t;
        part.position.z = -0.18 + (run.depth * t) / 2;
      } else {
        part.scale.setScalar(t);
        part.position.z = z;
      }
      return;
    }
    for (const { item, x, y, dx, dy, length, start } of pieces) {
      const f = Math.max(0, Math.min(1, (distance * t - start) / length));
      item.visible = f > 0;
      item.scale.x = (length * f + run.width) / (length + run.width);
      item.position.set(x + (dx * f) / 2 - base.x, y + (dy * f) / 2 - base.y, z);
      if (t < 1 && f > 0 && f < 1) motion.tips.set(run.system, [x + dx * f, y + dy * f, z]);
    }
    if (joint) {
      const core = finalize
        ? levels[run.system]
        : motion.elevation(run.system, levels?.[run.system] ?? data.datum);
      joint.visible = Math.abs(z - core) > 1e-6;
      joint.scale.z = Math.abs(z - core);
      joint.position.z = (z + core) / 2;
    }
  }

  let fading = null;
  function pins(hits, color, radius) {
    if (!hits?.length) return null;
    const mesh = new T.InstancedMesh(
      new T.SphereGeometry(radius, 10, 8),
      new T.MeshBasicMaterial({
        color,
        depthTest: false,
        depthWrite: false,
        transparent: true,
        opacity: 0.86,
      }),
      hits.length,
    );
    const matrix = new T.Matrix4();
    hits.forEach(({ at: [x, y, z] }, i) =>
      mesh.setMatrixAt(i, matrix.makeTranslation(x - base.x, y - base.y, z)),
    );
    mesh.renderOrder = 5;
    issues.add(mesh);
    return mesh;
  }
  function markers(current) {
    if (stage !== current) {
      stage = current;
      clear(issues);
      pins(current?.hits, 0xe13f44, 0.32);
      fading = pins(motion.cleared(), 0x0bb482, 0.47);
    }
    if (fading) fading.material.opacity = motion.fade() * 0.86;
  }

  function show(layer, live, level) {
    preparing = true;
    if (!data.meshes && live) {
      if (live.slab && !floor) {
        slabOrWall(live.slabProfile || data.slab, 0.18, "#d1dee6", "#698099").position.z = -0.18;
        floor = true;
      }
      while (walls.length < live.walls.length) {
        const profile = data.walls[live.walls[walls.length]];
        walls.push(slabOrWall(profile, data.height, "#e4ecf2", "#657d90"));
      }
      if (!upper.length) {
        walls.forEach((mesh, i) => {
          const t = motion.progress("walls", i);
          mesh.visible = t > 0;
          mesh.scale.z = t;
          if (t > 0 && t < 1 && live.wallAgents?.[i]) {
            const [x, y] = data.walls[live.walls[i]][0][0];
            motion.tips.set(live.wallAgents[i], [x, y, data.height * t]);
          }
        });
        while (routes.length < live.placed.length)
          routes.push(placeRun(live.placed[routes.length]));
        routes.forEach((r, i) => moveRun(r, i, live.step?.levels, live.built > 1));
      }
    }
    markers(live?.step);
    const count = live?.built || 1;
    const progress = motion.floors(count);
    // The upper storeys are created from checked, full-height geometry only.
    if (count > 1 && !upper.length) {
      walls.forEach((m) => {
        m.visible = true;
        m.scale.z = 1;
      });
      const a = floorTemplate(arc),
        m = floorTemplate(mep);
      upper.push({ a, m });
      scene.add(a, m);
    }
    while (upper.length && upper.length < count) {
      const a = upper[0].a.clone(),
        m = upper[0].m.clone();
      a.position.z = m.position.z = upper.length * data.height;
      scene.add(a, m);
      upper.push({ a, m });
    }
    arc.visible = !upper.length && layer !== "mep";
    mep.visible = !upper.length && layer !== "arc";
    issues.visible = layer !== "arc";
    upper.forEach(({ a, m }, i) => {
      const fraction = level ? (i === 0 ? 1 : 0) : Math.max(0, Math.min(1, progress - i));
      a.visible = layer !== "mep" && fraction > 0;
      m.visible = layer !== "arc" && fraction > 0;
      a.scale.z = m.scale.z = fraction;
      // Keep the bottom face of the slab anchored as a new level rises.
      a.position.z = m.position.z = i * data.height - 0.18 * (1 - fraction);
    });
    const height = data.height * (level ? 1 : progress);
    if (totalHeight !== height || selected !== level) {
      selected = level;
      totalHeight = height;
      resize();
      if (autoFit) fit();
    }
    preparing = false;
    render();
  }
  return { setData, resize, fit, show };
}
