// Emit only server-verified selection fields. Geometry stays in the short-lived process.
import { readFile } from "node:fs/promises";
import { SingleThreadedFragmentsModel } from "@thatopen/fragments";

const model = new SingleThreadedFragmentsModel("selection", await readFile(process.argv[2]), false);
try {
  const ids = model.getItemsWithGeometry();
  const items = {};
  for (let i = 0; i < ids.length; i += 2048) {
    const data = model.getItemsData(ids.slice(i, i + 2048), {
      attributesDefault: false,
      attributes: ["Name"],
    });
    for (const item of data) {
      items[item._localId.value] = [item._category.value, item._guid?.value, item.Name?.value];
    }
  }
  process.stdout.write(JSON.stringify({ schema: model.getMetadata().schema, items }));
} finally {
  model.dispose();
}
