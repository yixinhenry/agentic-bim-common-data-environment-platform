import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { FragmentsModels } from "@thatopen/fragments";

// Draw on camera and tile changes. Idle views and plans need no render loop.
export function makeScene(container, onPick, onError) {
  const fragments = new FragmentsModels();
  fragments.settings.maxUpdateRate = 50;
  fragments.settings.forceUpdateRate = 50;
  fragments.settings.forceUpdateBuffer = 100;
  const scene = new THREE.Scene();
  scene.background = new THREE.Color("#e5ecf2");
  const camera = new THREE.PerspectiveCamera(50, 1, 0.05, 10000);
  camera.position.set(4, 7, 6);
  const sun = new THREE.DirectionalLight("#fffaf0", 1.55);
  sun.position.set(6, 12, 7);
  scene.add(sun, new THREE.HemisphereLight("#fff", "#b5c8d8", 1.45));
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const dom = renderer.domElement;
  container.append(dom);
  const controls = new OrbitControls(camera, dom);
  controls.zoomToCursor = true;
  const models = [];
  let frame;
  function draw() {
    if (frame || !controls.enabled) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      if (controls.enabled) renderer.render(scene, camera);
    });
  }
  // A normal update immediately before a forced one throttles the latter.
  // Fit commits the final camera position in one operation.
  let fitting = false,
    timer;
  function move() {
    camera.updateMatrixWorld();
    draw();
    if (fitting || !models.length) return;
    void fragments.update();
    clearTimeout(timer);
    timer = setTimeout(() => void fragments.update(true), fragments.settings.maxUpdateRate + 1);
  }
  controls.addEventListener("change", move);

  function resize() {
    const w = container.clientWidth,
      h = container.clientHeight;
    if (!w || !h) return;
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    renderer.setSize(w, h);
    move();
  }
  new ResizeObserver(resize).observe(container);
  resize();

  async function add(bytes, modelId, kind, state) {
    const model = await fragments.load(bytes, { modelId });
    // Wait for the federated extent before asking the worker for visible tiles.
    model.frozen = true;
    model.object.userData.kind = kind;
    model.object.userData.state = state;
    scene.add(model.object);
    model.object.updateMatrixWorld();
    model.onViewUpdated.add(draw);
    model.tiles.onItemSet.add(draw);
    model.tiles.onBeforeDelete.add(draw);
    models.push(model);
    return model;
  }

  async function fit(parts) {
    const box = new THREE.Box3();
    for (const model of models) {
      if (!model.object.visible) continue;
      const ids = parts?.filter((p) => p.model === model).flatMap((p) => p.items);
      if (!ids) box.union(model.box);
      else if (ids.length) box.union(await model.getMergedBox(ids));
    }
    if (box.isEmpty()) return;
    const center = box.getCenter(new THREE.Vector3());
    // Fit all eight corners, including federations with widely separated origins.
    const half = box.getSize(new THREE.Vector3()).multiplyScalar(0.5);
    const eye = new THREE.Vector3(0.38, 0.71, 0.6).normalize();
    const right = new THREE.Vector3().crossVectors(camera.up, eye).normalize();
    const up = new THREE.Vector3().crossVectors(eye, right);
    const tangent = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
    let distance = 0.2;
    for (let i = 0; i < 8; i++) {
      const corner = new THREE.Vector3(
        i & 1 ? half.x : -half.x,
        i & 2 ? half.y : -half.y,
        i & 4 ? half.z : -half.z,
      );
      const span = Math.max(Math.abs(corner.dot(right)) / camera.aspect, Math.abs(corner.dot(up)));
      distance = Math.max(distance, corner.dot(eye) + (1.13 * span) / tangent + 0.06);
    }
    camera.far = Math.max(10000, distance * 10);
    camera.updateProjectionMatrix();
    camera.position.copy(eye).multiplyScalar(distance).add(center);
    controls.target.copy(center);
    fitting = true;
    controls.update();
    fitting = false;
    camera.updateMatrixWorld();
    for (const model of models) {
      if (model.frozen) {
        model.useCamera(camera);
        model.frozen = false;
      }
    }
  }

  let start;
  dom.addEventListener("pointerdown", (e) => {
    start = e.button === 0 && e.isPrimary ? new THREE.Vector2(e.clientX, e.clientY) : null;
  });
  dom.addEventListener("pointercancel", () => {
    start = null;
  });
  dom.addEventListener("pointerup", async (e) => {
    const mouse = new THREE.Vector2(e.clientX, e.clientY);
    const click = start && start.distanceTo(mouse) < 4;
    start = null;
    if (!click || !controls.enabled) return;
    try {
      const hits = await Promise.all(
        models.filter((m) => m.object.visible).map((m) => m.raycast({ camera, mouse, dom })),
      );
      const hit = hits.filter(Boolean).sort((a, b) => a.distance - b.distance)[0];
      onPick(hit ? { model: hit.fragments, id: hit.localId } : null, e.shiftKey);
    } catch {
      onError("Unable to pick this element.");
    }
  });
  return {
    models,
    add,
    fit,
    setActive(active) {
      controls.enabled = active;
      if (active) draw();
    },
    async update() {
      clearTimeout(timer);
      await fragments.update(true);
      draw();
    },
  };
}
