import assert from "node:assert/strict";
import test from "node:test";
import { Matrix4 } from "three";
import {
  indexModel,
  collectLevels,
  defaultLevel,
  PlanCache,
  projectedEdges,
  projectPart,
  planDrawing,
} from "../src/project-plans.js";

function model(kind, elevation) {
  return {
    object: { userData: { kind } },
    getItemsIdsWithGeometry: () => [15, 16, 17, 18, 19],
    getSpatialStructure: () => ({
      category: "IFCBUILDINGSTOREY",
      localId: null,
      children: [
        {
          localId: 11,
          children: [
            { category: "IFCWALL", children: [{ localId: 15 }, { localId: 16 }] },
            { category: "IFCSPACE", localId: 17 },
            { category: "IFCOPENINGELEMENT", localId: 18 },
          ],
        },
      ],
    }),
    getItemsData(ids) {
      assert.deepEqual(ids, [11]);
      return [
        {
          _localId: { value: 11 },
          Name: { value: kind + " floor" },
          Elevation: { value: elevation },
        },
      ];
    },
  };
}

test("storeys share elevations across disciplines, not STEP identifiers", async () => {
  const parts = await Promise.all(
    [model("ARC", 0), model("MEP", 0.0001), model("STR", -3)].map(indexModel),
  );
  const levels = collectLevels(parts.flat());
  assert.deepEqual(
    levels.map((l) => l.key),
    ["elevation:-3000", "elevation:0", "unassigned"],
  );
  const ground = defaultLevel(levels);
  assert.equal(ground.label, "ARC floor · 0 m");
  assert.deepEqual(
    ground.parts.map((p) => [p.kind, p.items]),
    [
      ["ARC", [15, 16]],
      ["MEP", [15, 16]],
    ],
  );
  assert.equal(ground.parts[0].categories.get(15), "IFCWALL");
  assert.equal(defaultLevel(levels, levels[0].key), levels[0]);
  assert.deepEqual(
    levels[2].parts.map((p) => p.items),
    [[19], [19], [19]],
  );
});

test("unassigned geometry never triggers a request for all metadata", async () => {
  const source = model("STR");
  source.getSpatialStructure = () => null;
  source.spaceIds = new Set([17]);
  source.getItemsData = () => assert.fail("must not query empty ids");
  const [part] = await indexModel(source);
  assert.equal(part.label, "Unassigned");
  assert.deepEqual(part.items, [15, 16, 18, 19]);
});

test("projection preserves world offsets and skips vertical edges", () => {
  const lines = [];
  projectedEdges(
    [1, 0, 2, 3, 4, 5, 3, 4, 5, 3, 9, 5],
    new Matrix4().makeTranslation(10, 2, -6),
    (...line) => lines.push(line),
  );
  assert.deepEqual(lines, [[11, 4, 13, 1]]);
  const drawing = planDrawing([
    { bounds: [0, 1, 2, 5], edges: 1 },
    { bounds: [-2, 3, 8, 4], edges: 2 },
    { edges: 0 },
  ]);
  assert.deepEqual(drawing.bounds, [-2, 1, 8, 5]);
  assert.throws(() => planDrawing([{ edges: 0 }]), /No visible edges/);
});

test("cache evicts by recency, entry count and edge count", () => {
  const cache = new PlanCache(2, 10);
  cache.set("a", { edges: 4 });
  cache.set("b", { edges: 4 });
  assert.ok(cache.get("a"));
  cache.set("c", { edges: 3 });
  assert.equal(cache.get("b"), undefined);
  cache.set("d", { edges: 8 });
  assert.equal(cache.get("a"), undefined);
  assert.equal(cache.get("c"), undefined);
  cache.set("d", { edges: 2 });
  cache.set("x", { edges: 11 });
  assert.equal(cache.get("x"), undefined);
  assert.equal(cache.count, 2);
});

test("cancelling a storey stops at the current batch without caching partial geometry", async () => {
  const controller = new AbortController();
  const items = Array.from({ length: 100 }, (_, i) => i);
  const requests = [];
  const source = {
    getItemsGeometry(ids) {
      requests.push(ids);
      controller.abort();
      return [];
    },
  };
  await assert.rejects(projectPart({ model: source, items }, controller.signal), {
    name: "AbortError",
  });
  assert.deepEqual(requests, [items.slice(0, 64)]);
});
