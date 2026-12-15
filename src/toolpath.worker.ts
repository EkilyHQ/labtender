import { MAX_COORDINATES } from "./toolpathCache";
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
  const runs: number[] = [];
  let filament = -1,
    last = -2;

  let positions = new Float32Array(65536),
    used = 0;
  const tooLarge = new Error("too large");
  let minX = Infinity,
    minY = Infinity,
    maxX = -Infinity,
    maxY = -Infinity;
  function point(a: number, b: number) {
    if (used + 3 > positions.length) {
      if (used + 3 > MAX_COORDINATES) throw tooLarge;
      const grown = new Float32Array(
        Math.min(MAX_COORDINATES, positions.length * 2),
      );
      grown.set(positions);
      positions = grown;
    }
    if (used % 6 === 0 && last !== filament) {
      if (runs.length >= 131072) throw tooLarge;
      runs.push(used, filament);
      last = filament;
    }
    positions[used++] = a;
    positions[used++] = b;
    positions[used++] = z;
    minX = Math.min(a, minX);
    minY = Math.min(b, minY);
    maxX = Math.max(a, maxX);
    maxY = Math.max(b, maxY);
  }
  try {
    // Don't retain a second array of every line in a multi-MB plate.
    // Count consumed source characters, throttled to avoid flooding the UI.
    let nextReport = 65536,
      nextReportTime = performance.now() + 60;
    for (let start = 0; start < data.length;) {
      if (start >= nextReport) {
        const now = performance.now();
        if (now >= nextReportTime) {
          self.postMessage({
            percent: Math.floor((start * 100) / data.length),
          });
          nextReportTime = now + 60;
        }
        nextReport = start + 65536;
      }
      const end = data.indexOf("\n", start);
      const line = data.slice(start, end < 0 ? data.length : end);
      start = end < 0 ? data.length : end + 1;
      if (!line) continue;
      if (line[0] === "F") {
        filament = Number(line.slice(1));
        continue;
      }
      if (line === "L") {
        index++;
        layers.push(used);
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
    if (!layers.length || !used) throw Error();
    const points = positions.slice(0, used);
    layers.push(points.length);
    self.postMessage(
      { points, layers, runs, minX, minY, maxX, maxY },
      { transfer: [points.buffer] },
    );
  } catch (error) {
    self.postMessage(error === tooLarge ? "too-large" : null);
  }
};
