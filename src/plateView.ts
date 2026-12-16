import type { Plot } from "./toolpathCache";

export type Bed = [number, number, number, number];
export type View = {
  angle: number;
  tilt: number;
  zoom: number;
  x: number;
  y: number;
};
export const initialView = (): View => ({
  angle: -0.45,
  tilt: 0.83,
  zoom: 1,
  x: 0,
  y: 0,
});
export function frameBed(plot: Plot, bounds?: Bed): Bed {
  if (
    bounds?.length === 4 &&
    bounds.every(Number.isFinite) &&
    bounds[2] > bounds[0] &&
    bounds[3] > bounds[1]
  )
    return bounds;
  const size = Math.ceil(Math.max(10, plot.maxX, plot.maxY) / 10) * 10;
  return [0, 0, size, size];
}
const surfaces: Record<string, [string, string, string, string]> = {
  "Textured PEI Plate": ["纹理 PEI 打印板", "#987239", "#dfbd77", "#3a2917"],
  "Smooth PEI Plate": ["光面 PEI 打印板", "#252b32", "#52575e", "#e1e6ef"],
  "Cool Plate": ["低温打印板", "#606564", "#a5adab", "#fafafa"],
  "Cool Plate SuperTack": ["低温增粘打印板", "#4f5651", "#929991", "#ffffff"],
  "Engineering Plate": ["工程打印板", "#373942", "#6d7179", "#ffffff"],
  "High Temp Plate": ["高温打印板", "#282e36", "#555860", "#ffffff"],
  "3D Effect Plate": ["3D 效果打印板", "#495266", "#949fb1", "#ffffff"],
};
export function plateName(type?: string) {
  return type && Object.hasOwn(surfaces, type)
    ? surfaces[type][0]
    : type || "板型未记录";
}
// Independent drawing in build coordinates. A1 and X2D share the 256 mm plate
// profile in Bambu Studio. Keep the grip and wiping tab outside the print area.
export function surface(type?: string) {
  const tile = document.createElement("canvas");
  tile.width = 258 * 4;
  tile.height = 276 * 4;
  const c = tile.getContext("2d")!;
  c.scale(4, 4);
  const [, base, shine, ink] =
    type && Object.hasOwn(surfaces, type)
      ? surfaces[type]
      : ["", "#465365", "#778597", "#ecf2ff"];
  const shape = new Path2D(
    "M8 8 H92 Q95 8 99 3 Q102 0 105 0 H154 Q157 0 161 5 Q163 8 166 8 H250 Q258 8 258 16 V268 Q258 276 250 276 H84 Q81 276 77 271 Q72 266 70 266 H8 Q0 266 0 258 V16 Q0 8 8 8 Z M108 6 H150 V8 H108 Z M225 266 H232 L238 273 H225 Z M236 266 H249 V273 H242 Z",
  );
  c.clip(shape, "evenodd");
  const gloss = c.createLinearGradient(0, 265, 180, 0);
  gloss.addColorStop(0, base);
  gloss.addColorStop(0.56, shine);
  gloss.addColorStop(1, base);
  c.fillStyle = gloss;
  c.fillRect(0, 0, 258, 276);
  if (type === "Textured PEI Plate") {
    const noise = document.createElement("canvas");
    noise.width = noise.height = 128;
    const n = noise.getContext("2d")!,
      pixels = n.createImageData(128, 128);
    let seed = 512;
    for (let i = 0; i < pixels.data.length; i += 4) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      const g = seed >>> 24;
      pixels.data.set([g, g, g, 45], i);
    }
    n.putImageData(pixels, 0, 0);
    c.globalCompositeOperation = "overlay";
    c.fillStyle = c.createPattern(noise, "repeat")!;
    c.fillRect(0, 0, 258, 276);
    c.globalCompositeOperation = "source-over";
  }
  c.lineWidth = 0.7;
  c.strokeStyle = "#ffffff80";
  c.stroke(shape);
  c.fillStyle = ink;
  c.font = "bold 5px system-ui";
  c.fillText((type || "").toUpperCase(), 86, 273, 130);
  c.font = "600 4px system-ui";
  c.fillText("256 × 256", 9, 262);
  c.fillStyle = "#cac6bb";
  c.fillRect(108, 1, 42, 4);
  return tile;
}
export function plateView(
  canvas: HTMLCanvasElement,
  plot: Plot,
  bounds: Bed,
  measured: boolean,
  view: View,
  board?: HTMLCanvasElement,
) {
  const ctx = canvas.getContext("2d")!;
  const ratio = Math.min(devicePixelRatio, 2);
  const w = (canvas.width = Math.round(canvas.clientWidth * ratio)),
    h = (canvas.height = Math.round(canvas.clientHeight * ratio));
  const [left, front, right, back] = bounds;
  const cx = (left + right) / 2,
    cy = (front + back) / 2;
  const ca = Math.cos(view.angle),
    sa = Math.sin(view.angle),
    st = Math.sin(view.tilt),
    ct = Math.cos(view.tilt);
  const sx = right - left,
    sy = back - front,
    sz = plot.points.at(-1) || 0;
  const scale =
    0.9 *
    view.zoom *
    Math.min(
      w / ((sx + 2) * Math.abs(ca) + (sy + 22) * Math.abs(sa)),
      h / (((sx + 2) * Math.abs(sa) + (sy + 22) * Math.abs(ca)) * st + sz * ct),
    );
  const ox = w / 2 + view.x * ratio,
    oy = h / 2 + view.y * ratio + (sz * ct * scale) / 2;
  ctx.save();
  ctx.setTransform(
    ca * scale,
    -sa * st * scale,
    sa * scale,
    ca * st * scale,
    ox,
    oy,
  );
  ctx.shadowBlur = 14 * ratio;
  ctx.shadowOffsetY = 5 * ratio;
  ctx.shadowColor = "#0008";
  if (board) {
    ctx.drawImage(board, -129, -137, 258, 276);
  } else {
    ctx.fillStyle = "#425773";
    ctx.fillRect(-sx / 2, -sy / 2, sx, sy);
    ctx.shadowColor = "transparent";
    ctx.strokeStyle = "#a0bbd8";
    ctx.lineWidth = ratio / scale;
    if (!measured) ctx.setLineDash([4, 4]);
    ctx.strokeRect(-sx / 2, -sy / 2, sx, sy);
  }
  ctx.restore();
  return { scale, ox, oy, cx, cy, ca, sa, ct, st, w, h, ratio };
}
type Frame = ReturnType<typeof plateView>;
type Pass = [start: number, end: number, tint: string];
const unknown = "#8998ad";
export function colorRuns(plot: Plot, colors: Map<number, string>) {
  return Array.from({ length: plot.runs.length / 2 }, (_, i): Pass => [
    plot.runs[2 * i],
    plot.runs[2 * i + 2] ?? plot.points.length,
    colors.get(plot.runs[2 * i + 1]) ?? colors.get(-1) ?? unknown,
  ]);
}
// A slider tick is centered at (layer-1)/(count-1), including the two endpoints.
// Sort by filament ID for stable stripes when the printer reverses tool order.
export function layerTrack(plot: Plot, colors: Map<number, string>) {
  const layerTools: number[][] = [];
  const count = plot.layers.length - 1;
  const c = document.createElement("canvas");
  c.width = Math.min(4096, Math.max(2, 2 * (count - 1)));
  c.height = 32;
  const ctx = c.getContext("2d")!;
  const runs = plot.runs;
  let r = 0;
  for (let i = 0; i < count; i++) {
    const start = plot.layers[i],
      end = plot.layers[i + 1];
    while (r + 2 < runs.length && runs[r + 2] <= start) r += 2;
    const indices = new Set<number>();
    for (let j = r; j < runs.length && runs[j] < end && start < end; j += 2)
      indices.add(runs[j + 1]);
    const tools = [...indices].sort((a, b) => a - b);
    layerTools.push(tools.length ? tools : [-1]);
    const palette = [
      ...new Set(tools.map((id) => colors.get(id) ?? colors.get(-1) ?? null)),
    ];
    if (!palette.length) palette.push(null);
    const unit = c.width / Math.max(1, count - 1);
    const x = Math.max(0, Math.round((i - 0.5) * unit));
    const right = count === 1 ? c.width : Math.round((i + 0.5) * unit);
    palette.forEach((tint, j) => {
      const y = Math.round((j * c.height) / palette.length);
      ctx.fillStyle = tint ?? unknown;
      ctx.fillRect(
        x,
        y,
        Math.max(1, right - x),
        Math.round(((j + 1) * c.height) / palette.length) - y,
      );
    });
  }
  return { image: "url(" + c.toDataURL() + ")", layerTools };
}

// Project both endpoints on the GPU. Depth testing keeps nearer walls visible
// even when the slicer happened to print the far wall last.
export function extrusionRenderer(plot: Plot) {
  // Bound the extra GPU copy and quad overdraw on large plates. The batched
  // canvas path keeps full resolution even on software renderers.
  if (plot.points.byteLength > 12 * 1024 * 1024) return;
  const target = document.createElement("canvas");
  const gl = target.getContext("webgl2", { alpha: true, antialias: true });
  if (!gl) return;
  const program = gl.createProgram();
  for (const [type, source] of [
    [
      gl.VERTEX_SHADER,
      `#version 300 es
 layout(location=0) in vec3 a;
 layout(location=1) in vec3 b;
 uniform vec2 center,origin,screen;
 uniform vec4 rotation;
 uniform float scale,width;
 out float shade;
 vec3 project(vec3 p){
   vec2 d=p.xy-center;
   vec2 xy=mat2(rotation.x,rotation.y,-rotation.y,rotation.x)*d;
   return vec3(origin+scale*vec2(xy.x,-dot(vec2(xy.y,p.z),rotation.wz)),(xy.y*rotation.z-p.z*rotation.w)/2048.);
 }
 void main(){
   vec3 u=project(a),v=project(b);
   vec2 dir=(v.xy-u.xy)/max(length(v.xy-u.xy),.00001);
   float side=(gl_VertexID%2==0)?-1.:1.;
   float along=(gl_VertexID<2)?-1.:1.;
   vec3 pos=along<0.?u:v;
   pos.xy+=(side*vec2(-dir.y,dir.x)+along*dir)*width*.5;
   gl_Position=vec4((pos.xy/screen*2.-1.)*vec2(1.,-1.),pos.z,1.);
   shade=1.-rotation.z*(.17*abs(dir.y)+.13*side*dir.x);
 }`,
    ],
    [
      gl.FRAGMENT_SHADER,
      `#version 300 es
 precision mediump float;
 uniform vec3 tint;
 in float shade;
 out vec4 pixel;
 void main(){pixel=vec4(tint*shade,1.);}`,
    ],
  ] as const) {
    const shader = gl.createShader(type)!;
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    gl.deleteProgram(program);
    return;
  }
  gl.useProgram(program);
  gl.enable(gl.DEPTH_TEST);
  gl.depthFunc(gl.LEQUAL);
  const buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, plot.points, gl.STATIC_DRAW);
  if (gl.getError() !== gl.NO_ERROR) {
    gl.deleteBuffer(buffer);
    gl.deleteProgram(program);
    return;
  }
  for (let i = 0; i < 2; i++) {
    gl.enableVertexAttribArray(i);
    gl.vertexAttribDivisor(i, 1);
  }
  const loc = (name: string) => gl.getUniformLocation(program, name);
  const center = loc("center"),
    origin = loc("origin"),
    rotation = loc("rotation"),
    scale = loc("scale"),
    width = loc("width"),
    screen = loc("screen"),
    tint = loc("tint");
  return {
    dispose() {
      gl.deleteBuffer(buffer);
      gl.deleteProgram(program);
      gl.getExtension("WEBGL_lose_context")?.loseContext();
    },
    render(
      ctx: CanvasRenderingContext2D,
      f: Frame,
      lineWidth: number,
      first: number,
      last: number,
      passes: Pass[],
    ) {
      if (gl.isContextLost()) return false;
      if (target.width !== f.w) target.width = f.w;
      if (target.height !== f.h) target.height = f.h;
      gl.viewport(0, 0, f.w, f.h);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.uniform2f(center, f.cx, f.cy);
      gl.uniform2f(origin, f.ox, f.oy);
      gl.uniform2f(screen, f.w, f.h);
      gl.uniform4f(rotation, f.ca, f.sa, f.ct, f.st);
      gl.uniform1f(scale, f.scale);
      gl.uniform1f(width, lineWidth);
      for (const [a, b, color] of passes) {
        const start = Math.max(first, a),
          end = Math.min(last, b);
        if (start >= end) continue;
        const rgb = parseInt(color.slice(1), 16);
        gl.uniform3f(
          tint,
          (rgb >> 16) / 255,
          ((rgb >> 8) & 255) / 255,
          (rgb & 255) / 255,
        );
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 24, start * 4);
        gl.vertexAttribPointer(1, 3, gl.FLOAT, false, 24, start * 4 + 12);
        gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, (end - start) / 6);
      }
      ctx.drawImage(target, 0, 0);
      return true;
    },
  };
}

export function renderPaths(
  canvas: HTMLCanvasElement,
  plot: Plot,
  f: Frame,
  layer: number,
  single: boolean,
  passes: Pass[],
  renderer: ReturnType<typeof extrusionRenderer>,
  segments?: number,
) {
  const { scale, ox, oy, cx, cy, ca, sa, ct, st, w, h, ratio } = f;
  const { points: p, layers } = plot;
  const first = layer && single ? layers[layer - 1] : 0;
  const last =
    single && segments !== undefined
      ? Math.min(layers[layer], first + segments * 6)
      : layer
        ? layers[layer]
        : p.length;
  const width = Math.max(ratio * 0.95, scale * 0.42);
  const ctx = canvas.getContext("2d")!;
  canvas.width = w;
  canvas.height = h;
  if (!renderer?.render(ctx, f, width, first, last, passes)) {
    ctx.save();
    ctx.translate(ox, oy);
    ctx.lineWidth = width;
    ctx.lineCap = "round";
    // Bound each canvas stroke on dense plates.
    for (const [a, b, tint] of passes) {
      const start = Math.max(first, a),
        end = Math.min(last, b);
      if (start >= end) continue;
      ctx.strokeStyle = tint;
      for (let j = start; j < end;) {
        const stop = Math.min(end, j + 6 * 8192);
        ctx.beginPath();
        for (; j < stop; j += 3) {
          const x = p[j] - cx,
            y = p[j + 1] - cy;
          const u = scale * (x * ca - y * sa),
            v = -scale * ((x * sa + y * ca) * st + p[j + 2] * ct);
          if (j % 6 === 0) ctx.moveTo(u, v);
          else ctx.lineTo(u, v);
        }
        ctx.stroke();
      }
    }
    ctx.restore();
  }
  if (!single || segments === undefined || layers[layer] === first) return;
  // Mark the previous extrusion endpoint, or the initial point at segment zero.
  const i = last === first ? first : last - 3;
  const x = p[i] - cx,
    y = p[i + 1] - cy;
  ctx.beginPath();
  ctx.arc(
    ox + scale * (x * ca - y * sa),
    oy - scale * ((x * sa + y * ca) * st + p[i + 2] * ct),
    5 * ratio,
    0,
    2 * Math.PI,
  );
  ctx.fillStyle = "#ff7137";
  ctx.shadowColor = "#14233e99";
  ctx.shadowBlur = 4 * ratio;
  ctx.fill();
  ctx.lineWidth = 2 * ratio;
  ctx.strokeStyle = "#fff";
  ctx.stroke();
}
