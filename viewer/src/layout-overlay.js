// Screen-space labels stay legible while the CAD camera zooms and pans.
export function layoutOverlay(ctx, xy, scale, data, showFixed) {
  const { layout, structure } = data;
  if (!layout && !structure) return;
  ctx.save();
  const fixed = "#b56a24";
  function line(a, b) {
    ctx.beginPath();
    ctx.moveTo(...xy(a));
    ctx.lineTo(...xy(b));
    ctx.stroke();
  }
  function shape(item, fill) {
    ctx.beginPath();
    for (const ring of [item.shape, ...(item.holes || [])]) {
      ctx.moveTo(...xy(ring[0]));
      for (const pt of ring.slice(1)) ctx.lineTo(...xy(pt));
      ctx.closePath();
    }
    ctx.fillStyle = fill;
    ctx.fill("evenodd");
  }
  function rect([x, y, u, v], fill, outline) {
    const [l, b] = xy([x, y]),
      [r, t] = xy([u, v]);
    ctx.fillStyle = fill;
    ctx.fillRect(l, t, r - l, b - t);
    if (outline) ctx.strokeRect(l, t, r - l, b - t);
  }
  if (layout) {
    for (const room of layout.spaces)
      shape(room, room.moved ? "#2484e326" : room.use === "exit" ? "#27a38d33" : "#ffffff22");
    for (const hall of layout.corridors) shape(hall, "#159d941f");
  }
  if (showFixed && structure) {
    ctx.strokeStyle = fixed;
    ctx.lineWidth = 1;
    ctx.setLineDash([5, 4]);
    for (const box of structure.cores) rect(box, "#f3bb521a", true);
    ctx.strokeStyle = "#97572166";
    ctx.setLineDash([8, 3, 2, 3]);
    for (const [x, y, u, v] of structure.grid) line([x, y], [u, v]);
    ctx.setLineDash([]);
    ctx.strokeStyle = "#8e5018";
    for (const box of structure.columns) rect(box, "#f3af53", true);
  }
  if (layout) {
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.lineJoin = "round";
    ctx.strokeStyle = "#08796e";
    ctx.lineWidth = 2.5;
    for (const item of layout.doors || layout.spaces) {
      if (!item.door) continue;
      ctx.strokeStyle = item.doorShift ? "#0b68d2" : "#08796e";
      ctx.lineWidth = item.doorShift ? 4 : 2.5;
      line(...item.door);
      if (item.doorShift) {
        ctx.save();
        ctx.strokeStyle = "#7f8795";
        ctx.lineWidth = 1.3;
        ctx.setLineDash([3, 2]);
        line(...item.doorShift);
        ctx.restore();
      }
    }
    for (const item of layout.spaces) {
      const coords = item.shape.map(xy);
      const xs = coords.map((p) => p[0]),
        ys = coords.map((p) => p[1]);
      const l = Math.min(...xs),
        r = Math.max(...xs),
        t = Math.min(...ys),
        b = Math.max(...ys);
      let x = (l + r) / 2,
        y = (t + b) / 2;
      const label = data.texts.find((e) => e[2] === item.id);
      if (label) {
        const pos = xy(label);
        if (item.wing === "N" || item.wing === "S") {
          x = pos[0];
          y = pos[1];
        } else y = pos[1];
      }
      const exit = item.use === "exit";
      const delta = item.area - item.before;
      const space = r - l > 42 && b - t > 36;
      const text = exit ? "Exit" : item.id;
      const ink = exit ? "#087568" : item.moved ? "#125aad" : "#203b4f";
      const details = space && !exit;
      const size = Math.min(
        14,
        Math.max(10, scale * 0.85),
        Math.max(8, (r - l - 4) / Math.max(1, text.length * 0.72)),
      );
      const shift = details ? 6 : 0;
      ctx.strokeStyle = "#f9fcff";
      ctx.lineWidth = 3.5;
      ctx.fillStyle = ink;
      ctx.font = "700 " + (exit ? 10 : size) + "px system-ui";
      ctx.strokeText(text, x, y - shift);
      ctx.fillText(text, x, y - shift);
      if (details) {
        const area = item.area.toFixed(1) + " m²";
        ctx.font = "600 10px system-ui";
        ctx.strokeText(area, x, y + 7);
        ctx.fillText(area, x, y + 7);
        if (Math.abs(delta) > 0.05 && r - l > 68 && b - t > 58) {
          const label = (delta > 0 ? "+" : "") + delta.toFixed(1);
          ctx.fillStyle = delta > 0 ? "#057465" : "#a04a27";
          ctx.strokeText(label, x, y + 19);
          ctx.fillText(label, x, y + 19);
        }
      }
    }
  }
  ctx.restore();
}
