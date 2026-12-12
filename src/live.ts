// A single HTTP stream per visible camera. Never retain the recording.
export async function pictures(
  body: ReadableStream<Uint8Array>,
  show: (blob: Blob) => Promise<void>,
) {
  const reader = body.getReader();
  let bytes = new Uint8Array(0);
  const decoder = new TextDecoder();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    const pending = new Uint8Array(bytes.length + value.length);
    pending.set(bytes);
    pending.set(value, bytes.length);
    bytes = pending;
    while (bytes.length) {
      const header = decoder.decode(bytes.subarray(0, 256));
      const end = header.indexOf("\r\n\r\n");
      if (end < 0) {
        if (bytes.length > 255) throw Error();
        break;
      }
      const size = Number(
        /Content-Length: (\d+)/i.exec(header.slice(0, end))?.[1],
      );
      if (!(size > 0 && size <= 4000000)) throw Error();
      const start = end + 4;
      if (bytes.length < start + size + 2) break;
      await show(
        new Blob([bytes.slice(start, start + size)], { type: "image/jpeg" }),
      );
      bytes = bytes.slice(start + size + 2);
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
      video.removeAttribute("src");
      video.load();
    }
  }
}
