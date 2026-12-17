import * as T from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
type Part = { positions: Float32Array; indices: Uint32Array; color?: number[] };
export function display(canvas: HTMLCanvasElement, parts: Part[]) {
  const scene = new T.Scene(),
    group = new T.Group();
  for (const part of parts) {
    const g = new T.BufferGeometry();
    g.setAttribute("position", new T.BufferAttribute(part.positions, 3));
    g.setIndex(new T.BufferAttribute(part.indices, 1));
    g.computeVertexNormals();
    const color = part.color
      ? new T.Color().fromArray(part.color)
      : new T.Color(0x76ace5);
    const material = new T.MeshStandardMaterial({
      color,
      side: T.DoubleSide,
      roughness: 0.57,
      metalness: 0.15,
      flatShading: true,
    });
    group.add(new T.Mesh(g, material));
  }
  const box = new T.Box3().setFromObject(group),
    center = box.getCenter(new T.Vector3()),
    size = box.getSize(new T.Vector3());
  const radius = size.length() / 2;
  if (!Number.isFinite(radius) || radius <= 0) throw Error();
  group.position.copy(center).negate();
  scene.add(group, new T.HemisphereLight(0xffffff, 0x889ac2, 1.8));
  const key = new T.DirectionalLight(0xffffff, 2.3);
  key.position.set(3, -4, 6);
  scene.add(key);
  const camera = new T.PerspectiveCamera(36, 1, radius / 100, radius * 100);
  camera.up.set(0, 0, 1);
  camera.position.set(1, -1.5, 1).setLength(radius * 3.4);
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: true,
  });
  renderer.setPixelRatio(Math.min(2, devicePixelRatio));
  const controls = new OrbitControls(camera, canvas);
  controls.minDistance = radius * 0.1;
  controls.maxDistance = radius * 25;
  const render = () => renderer.render(scene, camera);
  const resize = () => {
    const { clientWidth: w, clientHeight: h } = canvas;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    render();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  controls.addEventListener("change", render);
  resize();
  return {
    dimensions:
      size
        .toArray()
        .map((n) => +n.toFixed(2))
        .join(" × ") + " mm",
    reset: () => controls.reset(),
    dispose() {
      observer.disconnect();
      controls.dispose();
      group.children.forEach((c) => {
        if (c instanceof T.Mesh) {
          c.geometry.dispose();
          c.material.dispose();
        }
      });
      renderer.dispose();
    },
  };
}
