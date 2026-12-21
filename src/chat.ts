import { computed, ref, watch, onUnmounted, type Ref } from "vue";
export const channels = ["studio", "events", "board"] as const;
export type Channel = (typeof channels)[number];
export type LinkCard = {
  type: "file" | "device" | "task" | "material";
  node: string;
  device: string;
  key: string;
  label: string;
};
export type Message = {
  seq: number;
  name: string;
  node: string;
  mine: boolean;
  at: number;
  text: string;
  image: boolean;
  card: LinkCard | null;
};
type Status = {
  enabled: boolean;
  epoch: string;
  node: string;
  channels: Record<Channel, number>;
  unread: Record<Channel, number>;
  items: Message[];
  more: boolean;
};
function get(key: string) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function save(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {}
}
export function useChat(manage: Ref<boolean | null>) {
  const info = ref<Status>(),
    failed = ref(false),
    events = ref(get("chat.events") !== "off");
  const seen = ref<Record<string, number>>({});
  const count = (name: Channel) =>
    !info.value?.enabled ||
    (name === "events" && !events.value) ||
    seen.value[name] >= info.value.channels[name]
      ? 0
      : info.value.unread[name];
  const unread = computed(() => channels.reduce((n, c) => n + count(c), 0));
  function mark(channel: Channel, seq: number, epoch: string) {
    if (info.value?.epoch !== epoch || seq <= (seen.value[channel] || 0))
      return;
    seen.value[channel] = seq;
    save("chat.read." + epoch, JSON.stringify(seen.value));
  }
  let active: AbortController | undefined;
  let timer: number | undefined,
    failures = 0;
  function stop() {
    clearTimeout(timer);
    active?.abort();
    active = undefined;
  }
  async function refresh() {
    if (!manage.value || active || document.hidden) return;
    clearTimeout(timer);
    const request = (active = new AbortController());
    try {
      const params = new URLSearchParams();
      for (const c of channels) params.set(c, String(seen.value[c] || 0));
      params.set("epoch", info.value?.epoch || "");
      const res = await fetch("/manage/chat?" + params, {
        cache: "no-store",
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(6000)]),
      });
      if (active !== request) return;
      if (res.status === 403 || res.status === 401) info.value = undefined;
      if (!res.ok) throw Error();
      const s: Status = await res.json();
      if (!manage.value || active !== request) return;
      if (s.epoch !== info.value?.epoch)
        seen.value = JSON.parse(get("chat.read." + s.epoch) || "{}");
      info.value = s;
      failed.value = false;
      failures = 0;
    } catch {
      if (active === request) {
        failed.value = true;
        failures++;
      }
    } finally {
      if (active === request) {
        active = undefined;
        if (manage.value && !document.hidden)
          timer = window.setTimeout(
            refresh,
            5000 * 2 ** Math.min(3, Math.max(0, failures - 1)),
          );
      }
    }
  }
  function resume() {
    if (document.hidden) stop();
    else void refresh();
  }
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("online", resume);
  watch(
    manage,
    (ok) => {
      if (ok) refresh();
      else {
        stop();
        info.value = undefined;
        failed.value = false;
        failures = 0;
      }
    },
    { immediate: true },
  );
  watch(events, (v) => save("chat.events", v ? "on" : "off"));
  onUnmounted(() => {
    stop();
    document.removeEventListener("visibilitychange", resume);
    window.removeEventListener("online", resume);
  });
  return { info, failed, events, unread, mark, count, refresh };
}
