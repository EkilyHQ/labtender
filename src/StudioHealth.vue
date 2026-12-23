<script setup lang="ts">
import { computed } from "vue";
import { Activity, ChevronRight, Cpu, History, Network } from "@lucide/vue";
import { Button } from "@/components/ui/button";
import type { Device } from "./devices";
import type { Host, NodeInfo } from "./topology";
import { healthEvents, updatedAt } from "./studioHealth";
import ReplicaStatus from "./ReplicaStatus.vue";
import ResidentPanel from "./ResidentPanel.vue";
import StudioProtection from "./StudioProtection.vue";

const props = defineProps<{
  hosts: Host[];
  local?: NodeInfo;
  readings?: Device[];
  stale: boolean;
}>();
defineEmits<{ host: [id: string]; compute: [] }>();

const members = computed(() => props.hosts.filter((h) => !h.local));
const active = computed(() => props.hosts.filter((h) => h.online).length);
const workers = computed(() => props.hosts.filter((h) => h.online && h.slicer));
const receipts = computed(() => {
  const sharing = props.local?.sharing;
  if (sharing?.mismatch) return [];
  return (sharing?.peers ?? []).filter(
    (p) => !p.changed && p.copy && members.value.some((h) => h.id === p.node),
  );
});
const hostNames = computed(
  () => new Map(props.hosts.map((h) => [h.id, h.name])),
);
const links = computed(() =>
  props.hosts.map((h) => {
    const signals = (props.readings ?? []).filter((d) =>
      h.local ? !d.meshNode : d.meshNode === h.id,
    );
    const quality = signals.find((d) => d.meshQuality)?.meshQuality;
    const info = [];
    if (props.stale) info.push("上次记录");
    else if (h.local) info.push("本机");
    else {
      info.push(
        h.via && h.online
          ? "经 " + (hostNames.value.get(h.via) ?? "工作室成员") + " 中转"
          : h.state,
      );
      if (quality && h.online) {
        if (quality.slow) info.push("更新较慢");
        info.push("上报延迟 " + quality.delay + " 秒", "缺帧 " + quality.gaps);
      }
    }
    if (!props.stale)
      for (const d of signals) {
        if (d.online && d.readings?.wifiDbm != null)
          info.push(
            (d.nativeName || d.name) + " " + d.readings.wifiDbm + " dBm",
          );
      }
    return { h, info: info.join(" · ") };
  }),
);
const clock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});
</script>

<template>
  <section class="health p-4 sm:p-6 text-sm" aria-label="工作室运行状况">
    <div
      class="flex flex-wrap justify-between items-center gap-2 pb-4 border-b border-hairline"
    >
      <h2>工作室运行状况</h2>
      <span class="text-xs text-muted-foreground" v-if="stale"
        >{{ updatedAt(local?.updated) }} · 上次记录</span
      >
      <span v-else class="text-xs text-muted-foreground"
        >{{ active }} / {{ hosts.length }} 台主机在线</span
      >
    </div>
    <div class="columns mt-5">
      <div class="min-w-0">
        <h3><Network />连接质量</h3>
        <div class="mt-2 divide-y divide-hairline">
          <button
            v-for="{ h, info } in links"
            :key="h.id"
            type="button"
            :disabled="stale"
            @click="$emit('host', h.id)"
            class="w-full flex text-left gap-3 items-center py-3 hover:text-accent-foreground"
          >
            <i :class="{ live: !stale && h.online }" />
            <span class="min-w-0 flex-1">
              <b class="block">{{ h.name }}</b>
              <span
                class="block mt-1 text-xs text-muted-foreground leading-relaxed"
                >{{ info }}</span
              >
            </span>
            <ChevronRight
              v-if="!stale"
              class="size-4 shrink-0 text-muted-foreground"
            />
          </button>
        </div>
        <div class="pt-5 border-t border-hairline">
          <h3><Cpu />算力调度</h3>
          <p class="my-2 text-xs text-muted-foreground">
            {{
              stale
                ? "待更新"
                : workers.length
                  ? "提供切片服务 · " + workers.map((h) => h.name).join("、")
                  : "暂无可用的切片服务"
            }}
          </p>
          <div class="flex flex-wrap gap-2 mt-3">
            <Button size="sm" variant="outline" @click="$emit('compute')"
              >查看计算任务<ChevronRight
            /></Button>
            <ResidentPanel v-if="local?.sharing?.enabled && !stale" />
          </div>
        </div>
      </div>
      <div class="min-w-0">
        <h3><Activity />同步与容灾</h3>
        <ReplicaStatus
          local
          :name="local?.name ?? '本机'"
          :data="local?.sync"
          :stale="stale"
        />
        <details
          v-for="peer in receipts"
          :key="peer.node"
          class="border-t border-hairline py-3"
        >
          <summary class="cursor-pointer text-xs font-medium">
            {{ peer.name }} → 本机 · 同步详情
          </summary>
          <ReplicaStatus
            :local="false"
            :name="peer.name"
            :incoming="peer.copy"
            :data="
              peer.detail?.nodeId === peer.node ? peer.detail.sync : undefined
            "
            :stale="stale"
          />
        </details>
      </div>
    </div>
    <StudioProtection v-if="local?.sharing?.enabled" :stale="stale" />
    <details class="mt-5 pt-4 border-t border-hairline">
      <summary class="cursor-pointer font-medium">
        <History class="size-4 inline mr-1" />诊断日志 ·
        {{ healthEvents.length }}
      </summary>
      <p class="mt-2 text-xs text-muted-foreground">
        仅保留本次浏览最近 50 条状态变化和读取异常。离开看板后清空。
      </p>
      <ol
        v-if="healthEvents.length"
        class="mt-3 max-h-64 overflow-auto divide-y divide-hairline text-xs tabular-nums"
      >
        <li
          v-for="(event, index) in healthEvents"
          :key="index"
          class="flex flex-wrap gap-x-3 gap-y-1 py-2"
        >
          <time class="text-muted-foreground">{{
            clock.format(event.time)
          }}</time>
          <b
            >{{ event.area
            }}{{
              event.node && hostNames.has(event.node)
                ? " · " + hostNames.get(event.node)
                : ""
            }}</b
          >
          <span>{{ event.detail }}</span>
        </li>
      </ol>
      <p v-else class="mt-3 text-xs">暂无记录</p>
    </details>
  </section>
</template>

<style scoped>
.health {
  overflow-wrap: anywhere;
}
.columns {
  display: grid;
  gap: 1.5rem;
}
@container (min-width: 720px) {
  .columns {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.1fr);
    gap: 2.5rem;
  }
}
h2 {
  font-size: 1.1rem;
  font-weight: 650;
}
h3 {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-weight: 600;
}
h3 svg {
  width: 1rem;
  height: 1rem;
  color: var(--accent-foreground);
}
i {
  flex: none;
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 50%;
  background: var(--border);
}
.live {
  background: var(--ready-ink, var(--accent-foreground));
}
</style>
