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
  let busy = false;
  async function refresh() {
    if (!manage.value || busy) return;
    busy = true;
    try {
      const params = new URLSearchParams();
      for (const c of channels) params.set(c, String(seen.value[c] || 0));
      params.set("epoch", info.value?.epoch || "");
      const res = await fetch("/manage/chat?" + params, {
        cache: "no-store",
        signal: AbortSignal.timeout(6000),
      });
      if (res.status === 403 || res.status === 401) info.value = undefined;
      if (!res.ok) throw Error();
      const s: Status = await res.json();
      if (!manage.value) return;
      if (s.epoch !== info.value?.epoch)
        seen.value = JSON.parse(get("chat.read." + s.epoch) || "{}");
      info.value = s;
      failed.value = false;
    } catch {
      failed.value = true;
    } finally {
      busy = false;
    }
  }
  const timer = setInterval(refresh, 5000);
  watch(
    manage,
    (ok) => {
      if (ok) refresh();
      else info.value = undefined;
    },
    { immediate: true },
  );
  watch(events, (v) => save("chat.events", v ? "on" : "off"));
  onUnmounted(() => clearInterval(timer));
  return { info, failed, events, unread, mark, count, refresh };
}
