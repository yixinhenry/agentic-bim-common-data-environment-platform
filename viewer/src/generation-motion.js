// Interpolate only mutations received while watching a running job. No playback queue.
const clamp = (v) => Math.max(0, Math.min(1, v));
const ease = (t) => t * t * (3 - 2 * t);
const mix = (a, b, t) => a + (b - a) * t;
export function makeMotion() {
  const starts = { routes: [], walls: [], placed: [] };
  let now = 0,
    until = 0,
    height,
    adjustments;
  const tips = new Map();
  const at = (t) => ease(clamp((now - t.start) / t.duration));
  function floors(count) {
    return height ? mix(height.from, height.to, at(height)) : count;
  }
  function elevation(key, fallback) {
    if (!adjustments || !(key in adjustments.to)) return fallback;
    return mix(adjustments.from[key], adjustments.to[key], at(adjustments));
  }
  function reset() {
    for (const list of Object.values(starts)) list.length = 0;
    height = adjustments = null;
    until = 0;
    tips.clear();
  }
  function observe(before, live, enabled, time) {
    now = time;
    if (!enabled || !before || before.state !== "running" || live?.state !== "running") {
      reset();
      return;
    }
    for (const [kind, list] of Object.entries(starts)) {
      const start = before[kind].length;
      const count = live[kind].length - start;
      if (count <= 0) continue;
      const duration = kind === "walls" ? 520 : kind === "routes" ? 640 : 720;
      const stagger = Math.min(550, (count - 1) * (kind === "placed" ? 85 : 130));
      for (let i = 0; i < count; i++) {
        list[start + i] = { start: now + (stagger * i) / Math.max(1, count - 1), duration };
      }
      until = Math.max(until, now + stagger + duration);
    }
    if (live.built > before.built) {
      height = { from: floors(before.built), to: live.built, start: now, duration: 460 };
      until = Math.max(until, now + height.duration);
    }
    if (
      live.step &&
      before.step &&
      Object.keys(live.step.levels).some((k) => live.step.levels[k] !== before.step.levels[k])
    ) {
      const from = {};
      for (const [k, z] of Object.entries(before.step.levels)) from[k] = elevation(k, z);
      const remained = new Set(live.step.hits.map((h) => h.at.join(",")));
      const cleared = before.step.hits.filter((h) => !remained.has(h.at.join(",")));
      adjustments = { from, to: live.step.levels, cleared, start: now, duration: 600 };
      until = Math.max(until, now + 600);
    }
  }
  return {
    observe,
    reset,
    tips,
    elevation,
    floors,
    begin(time) {
      now = time;
      tips.clear();
    },
    active: () => now < until,
    cleared: () => (adjustments && at(adjustments) < 1 ? adjustments.cleared : null),
    fade: () => (adjustments ? 1 - at(adjustments) : 0),
    progress(kind, index) {
      const t = starts[kind][index];
      return t ? at(t) : 1;
    },
  };
}

export function partialPath(path, fraction) {
  if (fraction >= 1 || path.length === 1) return path;
  const lengths = path.slice(1).map(([x, y], i) => Math.hypot(x - path[i][0], y - path[i][1]));
  let remaining = lengths.reduce((a, b) => a + b, 0) * fraction;
  const points = [path[0]];
  for (let i = 0; i < lengths.length; i++) {
    if (remaining < lengths[i]) {
      points.push(path[i].map((a, k) => mix(a, path[i + 1][k], remaining / lengths[i])));
      break;
    }
    points.push(path[i + 1]);
    remaining -= lengths[i];
  }
  return points;
}
