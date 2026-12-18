import test from "node:test";
import assert from "node:assert/strict";
import { makeMotion, partialPath } from "../src/generation-motion.js";

const empty = { state: "running", routes: [], placed: [], walls: [], built: 1 };
const job = { ...empty, routes: [{}, {}], walls: [1, 2], placed: [{}], built: 4 };
test("growth follows path length through corners", () => {
  const path = [
    [0, 0],
    [2, 0],
    [2, 6],
  ];
  assert.deepEqual(partialPath(path, 0.5), [
    [0, 0],
    [2, 0],
    [2, 2],
  ]);
  assert.deepEqual(partialPath(path, 1), path);
});
test("batched live changes grow together, then converge to the latest floor", () => {
  const m = makeMotion();
  m.observe(empty, job, true, 100);
  m.begin(360);
  for (const field of ["walls", "placed", "routes"]) {
    assert.ok(m.progress(field, 0) > 0 && m.progress(field, 0) < 1);
  }
  assert.ok(m.progress("routes", 1) < m.progress("routes", 0));
  assert.ok(m.floors(4) > 1 && m.floors(4) < 4);
  m.observe(job, { ...job, built: 7 }, true, 360);
  m.begin(1800);
  assert.equal(m.floors(7), 7);
  assert.equal(m.active(), false);
});
test("only newly verified elevations and resolved intersections are animated", () => {
  const m = makeMotion();
  const one = { at: [1, 2, 3] },
    two = { at: [2, 3, 4] };
  const before = { ...empty, step: { hits: [one, two], levels: { Air: 2.6, Water: 2.6 } } };
  const next = { ...empty, step: { hits: [two], levels: { Air: 2.6, Water: 2.4 } } };
  m.observe(before, next, true, 0);
  m.begin(300);
  assert.deepEqual(m.cleared(), [one]);
  assert.equal(m.elevation("Water", 2.4), 2.5);
  assert.equal(m.elevation("Air", 2.6), 2.6);
  m.begin(650);
  assert.equal(m.cleared(), null);
  assert.equal(m.elevation("Water", 2.4), 2.4);
});
test("no replay on load, reconnect, stop, completion, or when motion is off", () => {
  const m = makeMotion();
  for (const [previous, next, enabled] of [
    [null, job, true],
    [empty, job, false],
    ...["failed", "stopped", "complete"].map((state) => [job, { ...job, state }, true]),
  ]) {
    m.observe(empty, job, true, 0);
    m.observe(previous, next, enabled, 100);
    assert.equal(m.active(), false);
    assert.equal(m.floors(4), 4);
    assert.equal(m.progress("routes", 1), 1);
  }
});
