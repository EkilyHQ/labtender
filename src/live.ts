// A single HTTP stream per visible camera. Never retain the recording.
export async function pictures(
  body: ReadableStream<Uint8Array>,
  show: (blob: Blob) => Promise<void>,
) {
  const reader = body.getReader();
  // Weak links can fragment a single image into thousands of tiny reads.
  // Grow once per size class and parse each header only once per frame.
  let bytes = new Uint8Array(16384);
  let length = 0,
    size = 0;
  const decoder = new TextDecoder();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    if (length + value.length > bytes.length) {
      const next = new Uint8Array(
        Math.max(length + value.length, bytes.length * 2),
      );
      next.set(bytes.subarray(0, length));
      bytes = next;
    }
    bytes.set(value, length);
    length += value.length;
    let offset = 0;
    let latest: Uint8Array<ArrayBuffer> | undefined;
    while (offset < length) {
      if (!size) {
        const header = decoder.decode(
          bytes.subarray(offset, Math.min(offset + 256, length)),
        );
        const end = header.indexOf("\r\n\r\n");
        if (end < 0) {
          if (length - offset > 255) throw Error();
          break;
        }
        size = Number(/Content-Length: (\d+)/i.exec(header.slice(0, end))?.[1]);
        if (!(size > 0 && size <= 4000000)) throw Error();
        offset += end + 4;
      }
      if (length - offset < size + 2) break;
      // After a stall several complete JPEGs can arrive together. Decode
      // only the most recent, preserving any partial next frame.
      latest = bytes.subarray(offset, offset + size);
      offset += size + 2;
      size = 0;
    }
    if (latest) await show(new Blob([latest], { type: "image/jpeg" }));
    if (offset) {
      bytes.copyWithin(0, offset, length);
      length -= offset;
    }
  }
}

function once(target: EventTarget, name: string, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    function finish(e: Event) {
      target.removeEventListener(name, finish);
      target.removeEventListener("error", finish);
      signal.removeEventListener("abort", finish);
      if (e.type === name) resolve();
      else reject(Error());
    }
    target.addEventListener(name, finish);
    target.addEventListener("error", finish);
    signal.addEventListener("abort", finish);
  });
}

export async function videoStream(
  video: HTMLVideoElement,
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  beforeDetach: () => void,
) {
  const Source =
    (window as Window & { ManagedMediaSource?: typeof MediaSource })
      .ManagedMediaSource ?? window.MediaSource;
  const codec = 'video/mp4; codecs="avc1.641029"';
  if (!Source?.isTypeSupported(codec)) throw new Error("unsupported");
  const media = new Source();
  const url = URL.createObjectURL(media);
  video.disableRemotePlayback = true;
  video.muted = true;
  video.src = url;
  try {
    await once(media, "sourceopen", signal);
    const buffer = media.addSourceBuffer(codec);
    // A late viewer joins at the next IDR. Rebase its timestamps to this player.
    buffer.mode = "sequence";
    const reader = body.getReader();
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer.appendBuffer(value.slice());
      await once(buffer, "updateend", signal);
      const ranges = buffer.buffered;
      if (!ranges.length) continue;
      const end = ranges.end(ranges.length - 1);
      if (end - video.currentTime > 1.4)
        video.currentTime = Math.max(
          ranges.start(ranges.length - 1),
          end - 0.45,
        );
      if (video.paused) void video.play().catch(() => {});
      if (video.currentTime - ranges.start(0) > 12) {
        buffer.remove(0, video.currentTime - 5);
        await once(buffer, "updateend", signal);
      }
    }
  } finally {
    URL.revokeObjectURL(url);
    if (video.src === url) {
      beforeDetach();
      video.removeAttribute("src");
      video.load();
    }
  }
}
