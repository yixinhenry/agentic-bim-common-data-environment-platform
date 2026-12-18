// The CAD and project viewers keep their own cameras and share the same controls.
export const colors = { Air: "#008c7b", Water: "#2563eb", Power: "#d97706" };
export const $ = (id) => document.getElementById(id);
export function makeToolbar({ layers, onView, onLayer, onLevel, onFit, onError }) {
  const header = document.querySelector("header");
  header.innerHTML = `
    <div class="switch" id="view" role="group" aria-label="View">
      <button data-view="2d" disabled>2D</button>
      <button data-view="3d" disabled>3D</button>
    </div>
    <div class="switch" id="layer" role="group" aria-label="Discipline"></div>
    <div class="spacer"></div>
    <select id="floor" aria-label="Storey" hidden></select>
    <div class="tools">
      <button id="fit" aria-label="Fit to view" title="Fit to view">
        <svg viewBox="0 0 24 24"><path d="M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5"/><rect x="8" y="8" width="8" height="8" rx="1"/></svg>
      </button>
      <button id="full" aria-label="Full screen" title="Full screen">
        <svg viewBox="0 0 24 24"><path d="M4 10V4h6m4 0h6v6M4 14v6h6m4 0h6v-6"/></svg>
      </button>
    </div>`;
  const level = $("floor");
  const views = Array.from($("view").children);
  const buttons = layers.map((key) => {
    const button = document.createElement("button");
    button.dataset.layer = key;
    button.textContent = key === "both" ? "Federated" : key.toUpperCase();
    button.disabled = true;
    $("layer").append(button);
    return button;
  });
  for (const button of views) button.onclick = () => onView(button.dataset.view);
  for (const button of buttons) button.onclick = () => onLayer(button.dataset.layer);
  level.onchange = () => onLevel(level.value);
  $("fit").onclick = onFit;
  $("full").onclick = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await $("workspace").requestFullscreen();
    } catch {
      onError("Full screen unavailable. Try browser zoom.");
    }
  };
  document.addEventListener("fullscreenchange", () => {
    const name = document.fullscreenElement ? "Exit full screen" : "Full screen";
    $("full").setAttribute("aria-label", name);
    $("full").title = name;
  });
  let menu = "";
  return function update({
    view,
    layer,
    available,
    has3d = true,
    has2d = true,
    options = [],
    selected,
  }) {
    for (const b of buttons) {
      b.disabled = !available.includes(b.dataset.layer);
      b.setAttribute("aria-pressed", b.dataset.layer === layer);
    }
    for (const b of views) {
      b.disabled = b.dataset.view === "3d" ? !has3d : !has2d;
      b.setAttribute("aria-pressed", b.dataset.view === view);
    }
    level.hidden = !options.length;
    const key = JSON.stringify(options);
    if (key !== menu) {
      level.replaceChildren(...options.map(([id, label]) => new Option(label, id)));
      menu = key;
    }
    if (!level.hidden) {
      level.value = selected;
      level.title = level.selectedOptions[0]?.textContent || "Storey";
    }
  };
}
