// Classic worker: keep the OCCT runtime and all parsing outside the UI thread.
self.onmessage = async ({ data: { script, wasm, bytes } }) => {
  try {
    importScripts(script);
    const api = await self.occtimportjs({ locateFile: () => wasm });
    const result = api.ReadStepFile(new Uint8Array(bytes), null);
    if (!result.success || !result.meshes.length || result.meshes.length > 4000)
      throw Error();
    let total = 0;
    const buffers = [];
    const meshes = result.meshes.map((m) => {
      const positions = new Float32Array(m.attributes.position.array);
      const indices = new Uint32Array(m.index.array);
      total += indices.length;
      if (
        total > 4500000 ||
        positions.length > 13500000 ||
        !positions.every(Number.isFinite) ||
        indices.some((i) => i >= positions.length / 3)
      )
        throw Error();
      buffers.push(positions.buffer, indices.buffer);
      return { positions, indices, color: m.color };
    });
    self.postMessage(meshes, buffers);
  } catch {
    self.postMessage(null);
  }
};
