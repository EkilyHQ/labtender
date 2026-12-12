// A display approximation of positive extrusion moves, never machine input.
self.onmessage = ({ data }: MessageEvent<string>) => {
  let x = 0,
    y = 0,
    z = 0,
    e = 0,
    relative = false,
    relativeE = true,
    index = -1;
  const layers: number[] = [];
  const positions: number[] = [];
  let minX = Infinity,
    minY = Infinity,
    maxX = -Infinity,
    maxY = -Infinity;
  function point(a: number, b: number) {
    positions.push(a, b, z);
    minX = Math.min(a, minX);
    minY = Math.min(b, minY);
    maxX = Math.max(a, maxX);
    maxY = Math.max(b, maxY);
    if (positions.length > 3600000) throw Error();
  }
  try {
    for (const line of data.split("\n")) {
      if (!line) continue;
      if (line === "L") {
        index++;
        layers.push(positions.length);
        continue;
      }
      if (line[0] === "Z") {
        z = +line.slice(1);
        continue;
      }
      if (line === "G90" || line === "G91") {
        relative = line === "G91";
        continue;
      }
      if (line === "M83" || line === "M82") {
        relativeE = line === "M83";
        continue;
      }
      if (line === "G92 E0") {
        e = 0;
        continue;
      }
      const args = line.split(/\s+/);
      const cmd = args.shift();
      let nx = x,
        ny = y,
        ex = 0,
        i = 0,
        j = 0;
      for (const arg of args) {
        const v = +arg.slice(1);
        if (!Number.isFinite(v)) throw Error();
        switch (arg[0]) {
          case "X":
            nx = v + (relative ? x : 0);
            break;
          case "Y":
            ny = v + (relative ? y : 0);
            break;
          case "E":
            ex = v - (relativeE ? 0 : e);
            e += ex;
            break;
          case "I":
            i = v;
            break;
          case "J":
            j = v;
            break;
        }
      }
      if (
        index >= 0 &&
        ex > 0 &&
        (nx !== x || ny !== y) &&
        Math.min(x, y, nx, ny) >= 0 &&
        Math.max(x, y, nx, ny) <= 400 &&
        Number.isFinite(z)
      ) {
        const radius = Math.hypot(i, j);
        if ((cmd === "G2" || cmd === "G3") && radius > 0 && radius < 1000) {
          const a = Math.atan2(-j, -i);
          let delta = Math.atan2(ny - y - j, nx - x - i) - a;
          if (cmd === "G2" && delta > 0) delta -= Math.PI * 2;
          if (cmd === "G3" && delta < 0) delta += Math.PI * 2;
          const count = Math.min(
            96,
            Math.ceil(Math.abs(delta) * Math.sqrt(radius * 3)),
          );
          let px = x,
            py = y;
          for (let n = 1; n < count; n++) {
            point(px, py);
            const t = a + (delta * n) / count;
            px = x + i + radius * Math.cos(t);
            py = y + j + radius * Math.sin(t);
            point(px, py);
          }
          point(px, py);
        } else point(x, y);
        point(nx, ny);
      }
      x = nx;
      y = ny;
    }
    if (!layers.length || !positions.length) throw Error();
    const points = new Float32Array(positions);
    layers.push(points.length);
    self.postMessage(
      { points, layers, minX, minY, maxX, maxY },
      { transfer: [points.buffer] },
    );
  } catch {
    self.postMessage(null);
  }
};
