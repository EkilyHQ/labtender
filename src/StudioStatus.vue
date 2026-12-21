<script setup lang="ts">
import { computed } from "vue";
import { Laptop, Network, Unplug } from "@lucide/vue";
import type { SharedNode } from "./mesh";
import SyncBadge from "./SyncBadge.vue";

const props = defineProps<{ local: string; nodes: SharedNode[] }>();
const offline = computed(() => props.nodes.filter((n) => n.offline).length);
const count = computed(() => props.nodes.length + 1);
const connected = computed(() => count.value - offline.value);
const relay = computed(() => props.nodes.filter((n) => n.via).length);
const summary = computed(() =>
  [
    connected.value + " 台主机在线",
    relay.value ? "其中 " + relay.value + " 台经工作室中转" : "",
    offline.value ? offline.value + " 台离线，已同步的记录仍可查看" : "",
  ]
    .filter(Boolean)
    .join(" · "),
);
const date = new Intl.DateTimeFormat("zh-CN", {
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
function path(n: SharedNode) {
  if (n.offline)
    return n.snapshotAt
      ? "离线 · 设备快照 " + date.format(n.snapshotAt * 1000)
      : "离线";
  if (!n.via) return "直连";
  const name = props.nodes.find((host) => host.nodeId === n.via)?.name;
  return name ? "经 " + name + " 中转" : "中转连接";
}
</script>
<template>
  <SyncBadge
    scope="工作室"
    :label="'主机 ' + connected + '/' + count"
    :note="summary"
    show-label
  >
    <ul class="mt-3 max-h-[45dvh] overflow-auto divide-y divide-hairline">
      <li>
        <Laptop /><span>{{ local }}</span
        ><small>本机</small>
      </li>
      <li v-for="node in nodes" :key="node.nodeId">
        <component
          :is="node.offline ? Unplug : Network"
          :class="{ offline: node.offline }"
        />
        <span>{{ node.name }}</span>
        <small :class="{ offline: node.offline }">{{ path(node) }}</small>
      </li>
    </ul>
  </SyncBadge>
</template>
<style scoped>
ul {
  padding: 0;
  margin-bottom: 0;
}
li {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) minmax(0, auto);
  align-items: center;
  gap: 0.65rem;
  padding-block: 0.75rem;
  overflow-wrap: anywhere;
}
li svg {
  color: var(--primary);
  width: 1rem;
  height: 1rem;
}
small {
  color: var(--muted-foreground);
  text-align: right;
  font-size: 0.75rem;
}
.offline {
  color: var(--warning);
}
</style>
