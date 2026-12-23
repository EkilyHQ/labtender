<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
import { computed, onBeforeUnmount, ref } from "vue";
import { ChevronDown, RefreshCw, Spool } from "@lucide/vue";
import { address, route } from "./mesh";
import { date } from "./taskDetails";
import { weight } from "./studioReport";
import { manager } from "./studioRequest";
const props = defineProps<{ device: string; record: number; readOnly?: boolean }>();
type Material = {
  kind: string;
  rgb: string | null;
  name?: string | null;
  filament?: number | null;
  nozzle?: number | null;
};
type Feed = Material & {
  slot: number;
  nozzle: number;
  tag: string;
  profile: string;
};
type Change = {
  seq: number;
  feed: Feed;
  manual: boolean;
  matched: number | null;
  transition?: "refill" | "slot" | "nozzle" | "material" | null;
  point: {
    stamp: number;
    layer: number | null;
    progress: number | null;
    line: number | null;
    previous: number | null;
    prevLayer: number | null;
    prevProgress?: number | null;
    prevLine: number | null;
  };
};
const transitions = {
  refill: "同路换卷",
  slot: "同路换槽",
  nozzle: "切换喷嘴",
  material: "切换耗材",
};
const methods = {
  position: "按执行行估算",
  timing: "按层内时间估算",
  layer: "按层估算",
  single: "单一来源",
  unsplit: "未能分摊",
};
type Info = {
  device: string;
  record: number;
  revision: string;
  tracked: boolean;
  finished: boolean;
  partial: boolean;
  conflict?: boolean;
  verified: boolean;
  more: boolean;
  planned: (Material & { grams: number | null })[];
  selected: Feed[];
  events: Change[];
  legacy: (Material & { tag: string; inferred: boolean })[];
  parts: {
    filament: number;
    method: keyof typeof methods;
    feed: Feed;
    grams: number;
    low: number;
    high: number;
    inferred?: boolean;
    cost: number | null;
    price: number | null;
  }[];
};
const localHistory = computed(() => props.record >= 2 ** 48);
const sourceId = computed(() =>
  localHistory.value ? props.device : address(props.device).id,
);
const url = computed(() => {
  const path = "/manage/history-links/" + props.record + "/feeds?device=" +
    encodeURIComponent(sourceId.value);
  return localHistory.value ? path : route(props.device, path);
});
const lifetime = new AbortController();
const open = ref(false),
  data = ref<Info>(),
  rolls = ref<Record<string, string>>({}),
  busy = ref(false),
  message = ref(""),
  error = ref(""),
  editing = ref<number>(),
  tag = ref(""),
  at = ref(0);
const pages = ref<number[]>([]);
const name = (m: Material) =>
  [m.kind, m.name || (m.rgb ? "#" + m.rgb : "")].filter(Boolean).join(" · ") ||
  "材料未知";
const slot = (f: Feed) =>
  (f.slot === 254 || f.slot === 255
    ? "外置 " + (f.slot - 253)
    : "AMS " + (1 + Math.floor(f.slot / 4)) + " · " + (1 + (f.slot % 4))) +
  " / 喷嘴 " +
  f.nozzle;
const roll = (s: string) =>
  s ? rolls.value[s] || "卷 …" + s.slice(-6) : "未识别卷";
const clock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
const hour = (t: number) => clock.format(t * 1000);
function coordinates({ point: p }: Change) {
  const span = (prev: number | null | undefined, now: number, unit = "") =>
    (prev != null && prev !== now ? prev + unit + " → " : "") + now + unit;
  return [
    p.layer != null ? "第 " + span(p.prevLayer, p.layer) + " 层" : "层号未知",
    p.progress != null && span(p.prevProgress, p.progress, "%"),
    p.line && "行 " + span(p.prevLine, p.line),
  ]
    .filter(Boolean)
    .join(" · ");
}
function edit(c: Change) {
  editing.value = c.seq;
  tag.value = c.manual ? c.feed.tag : "";
  error.value = message.value = "";
}
async function fetchPage(offset: number) {
  const [result, catalog] = await Promise.all([
    manager<Info>(url.value + "&after=" + offset, lifetime.signal),
    manager<{ rolls: Record<string, { label: string }> }>(
      "/manage/roll-weights",
      lifetime.signal,
    ).catch(() => null),
  ]);
  if (
    result.device !== sourceId.value ||
    result.record !== props.record
  )
    throw Error("供料记录与任务不符，请重新打开。");
  rolls.value = Object.fromEntries(
    Object.entries(catalog?.rolls || {})
      .filter(([, v]) => !!v.label)
      .map(([k, v]) => [k, v.label]),
  );
  if (!catalog) message.value = "暂时无法读取无标签卷清单。";
  data.value = result;
  at.value = offset;
}
async function load(to: "first" | "next" | "back" = "first") {
  if (busy.value) return;
  busy.value = true;
  error.value = message.value = "";
  editing.value = undefined;
  const offset =
    to === "first"
      ? 0
      : to === "back"
        ? pages.value.at(-1)
        : data.value?.events.at(-1)?.seq;
  const old = at.value;
  try {
    await fetchPage(offset || 0);
    if (to === "next") pages.value.push(old);
    else if (to === "back") pages.value.pop();
    else pages.value = [];
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function save(c: Change) {
  if (props.readOnly || busy.value || !data.value || editing.value !== c.seq) return;
  busy.value = true;
  message.value = error.value = "";
  try {
    const saved = await manager<{ saved: boolean }>(
      url.value,
      lifetime.signal,
      {
        revision: data.value.revision,
        seq: c.seq,
        tag: tag.value,
        confirm: true,
      },
    );
    if (!saved.saved) throw Error("请刷新后核对更改。");
    editing.value = undefined;
    await fetchPage(at.value);
    message.value = tag.value ? "已登记这次供料" : "已撤销这次手动登记";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function toggle() {
  open.value = !open.value;
  if (open.value && !data.value) void load();
}
onBeforeUnmount(() => lifetime.abort());
</script>
<template>
  <div class="supplies text-xs wrap-anywhere border-t border-t-hairline mt-4">
    <button
      type="button"
      :aria-expanded="open"
      class="toggle row"
      @click="toggle"
    >
      <Spool />供料记录<ChevronDown class="push" />
    </button>
    <div v-if="open" class="body mt-3 bg-muted px-4 py-3.5">
      <div class="row">
        <b v-if="data">{{
          data.tracked ? "实际供料追踪" : "按历史切片登记"
        }}</b>
        <span v-if="busy">正在核对…</span>
        <Button
          variant="link"
          size="inline"
          class="row push"
          :disabled="busy"
          @click="load()"
        >
          <RefreshCw />刷新记录
        </Button>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-if="message" role="status">{{ message }}</p>
      <template v-if="data">
        <p v-if="data.conflict" role="alert">
          这次用料的记录不一致，暂未扣料，请核对实体卷。
        </p>
        <p v-else-if="data.partial" role="alert">
          供料记录不完整。仅对能匹配到唯一料卷的耗材推断成本，重量来自切片估算。
        </p>
        <p v-else-if="!data.tracked">
          历史卷关联可能包含推断，材料和颜色沿用切片。
        </p>
        <p v-else>重量取自切片。位置和用量均为估算，打印百分比只作时间记录。</p>
        <h4>切片耗材</h4>
        <div
          class="line flex items-center flex-wrap justify-between px-0 py-0.5"
          v-for="(m, i) in data.planned"
          :key="i"
        >
          <span
            ><i :style="{ background: m.rgb ? '#' + m.rgb : '' }" />耗材
            {{ m.filament ?? i + 1 }} · {{ name(m)
            }}{{ m.nozzle ? " · 喷嘴 " + m.nozzle : "" }}</span
          >
          <b>{{ weight(m.grams, true) }}</b>
        </div>
        <p v-if="!data.planned.length">还没有可用的切片明细。</p>
        <template v-if="data.legacy.length">
          <h4>历史卷关联</h4>
          <div
            class="line flex items-center flex-wrap justify-between px-0 py-0.5"
            v-for="(m, i) in data.legacy"
            :key="i"
          >
            <span>{{ name(m) }}</span><span :title="m.tag"
              >{{ roll(m.tag) }}{{ m.inferred ? " · 推断" : "" }}</span
            >
          </div>
        </template>
        <template v-if="data.selected.length">
          <h4>开印选择 · {{ data.verified ? "切片已核对" : "未核对原件" }}</h4>
          <div
            class="line flex items-center flex-wrap justify-between px-0 py-0.5"
            v-for="(f, i) in data.selected"
            :key="i"
          >
            <span
              ><i :style="{ background: f.rgb ? '#' + f.rgb : '' }" />耗材
              {{ f.filament }} · {{ name(f) }}</span
            >
            <span :title="f.tag">{{ slot(f) }} · {{ roll(f.tag) }}</span>
          </div>
        </template>
        <template v-if="data.tracked">
          <h4>设备上报</h4>
          <p v-if="!data.events.length">未收到可靠的活动槽位。</p>
          <div class="events">
            <div
              v-for="c in data.events"
              :key="c.seq"
              class="event px-0 py-2 border-t border-t-hairline"
            >
              <div
                class="line flex items-center flex-wrap justify-between px-0 py-0.5"
              >
                <b
                  ><i
                    :style="{ background: c.feed.rgb ? '#' + c.feed.rgb : '' }"
                  />{{ name(c.feed) }}</b
                >
                <span v-if="c.transition">{{ transitions[c.transition] }}</span>
                <span>{{ slot(c.feed) }}</span>
              </div>
              <div
                class="line flex items-center flex-wrap justify-between px-0 py-0.5"
              >
                <span :title="date(c.point.stamp)"
                  >{{ c.point.previous ? hour(c.point.previous) + " – " : ""
                  }}{{ hour(c.point.stamp) }} · {{ coordinates(c) }}</span
                >
                <span :title="c.feed.tag"
                  >{{ c.matched ? "耗材 " + c.matched + " · " : ""
                  }}{{ roll(c.feed.tag) }}{{ c.manual ? " · 手动" : "" }}</span
                >
                <button
                  v-if="!readOnly && !data.conflict && data.finished && (!c.feed.tag || c.manual)"
                  :disabled="busy"
                  @click="edit(c)"
                >
                  {{ c.manual ? "修改登记" : "登记用卷" }}
                </button>
              </div>
              <div
                v-if="editing === c.seq"
                class="assign p-2.5 bg-card rounded-md"
              >
                <p v-if="!Object.keys(rolls).length">
                  请先在「耗材库 → 卷重与余量」登记无标签卷。
                </p>
                <NativeSelect
                  v-model="tag"
                  aria-label="选择实际耗材卷"
                  :disabled="busy"
                >
                  <option value="">
                    {{ c.manual ? "撤销手动登记" : "选择已登记的无标签卷" }}
                  </option>
                  <option v-for="(label, key) in rolls" :key="key" :value="key">
                    {{ label }}
                  </option>
                </NativeSelect>
                <p>
                  仅关联这次供料，不改设备上报。若中途换过卷但没有上报，请保留未知。
                </p>
                <div class="row">
                  <Button
                    variant="secondary"
                    :disabled="busy"
                    @click="editing = undefined"
                  >
                    取消
                  </Button>
                  <Button
                    class="confirm"
                    :disabled="busy || tag === c.feed.tag"
                    @click="save(c)"
                  >
                    {{ tag ? "确认登记" : "确认撤销" }}
                  </Button>
                </div>
              </div>
            </div>
          </div>
          <div class="row" v-if="pages.length || data.more">
            <Button
              variant="link"
              size="inline"
              v-if="pages.length"
              :disabled="busy"
              @click="load('back')"
            >
              上一页
            </Button>
            <Button
              variant="link"
              size="inline"
              v-if="data.more"
              :disabled="busy"
              @click="load('next')"
            >
              下一页
            </Button>
          </div>
          <h4>按卷用量与费用</h4>
          <p v-if="!data.parts.length">暂无可核实的分配结果。</p>
          <div
            class="portion px-0 py-2 border-t border-t-hairline"
            v-for="(p, i) in data.parts"
            :key="i"
          >
            <div
              class="line flex items-center flex-wrap justify-between px-0 py-0.5"
            >
              <b :title="p.feed.tag"
                >耗材 {{ p.filament }} ·
                {{ p.method === "unsplit" ? "多卷合计" : roll(p.feed.tag) }}</b
              >
              <b
                >{{ weight(p.grams, true) }} ·
                {{ p.cost == null ? "未计价" : "约 ¥" + p.cost.toFixed(2) }}</b
              >
            </div>
            <div
              class="line flex items-center flex-wrap justify-between px-0 py-0.5"
            >
              <span
                >{{ p.inferred ? "推断" : methods[p.method]
                }}<template v-if="p.high > p.low">
                  · {{ weight(p.low, true) }} –
                  {{ weight(p.high, true) }}</template
                ></span
              >
              <span v-if="p.price != null">¥{{ p.price }} / kg</span>
            </div>
          </div>
        </template>
      </template>
    </div>
  </div>
</template>
<style scoped>
.toggle {
  font-weight: 620;
  font-size: 14px;
  width: 100%;
  padding: 14px 0 0;
  color: var(--foreground);
}
button,
.toggle svg {
  color: var(--accent-foreground);
}
.toggle[aria-expanded="true"] .push {
  transform: rotate(180deg);
}
.body {
  border-radius: 13px;
}
h4 {
  margin: 16px 0 7px;
}
p,
.line {
  font-size: 12px;
  color: var(--muted-foreground);
}
p {
  margin: 6px 0;
}
[role="alert"] {
  color: var(--warning);
}
[role="status"] {
  color: var(--success);
}
.line {
  gap: 3px 10px;
}
.line b {
  color: var(--foreground);
  font-weight: 570;
}
i {
  display: inline-block;
  width: 11px;
  height: 11px;
  border: 1px solid #80808070;
  border-radius: 50%;
  vertical-align: -1px;
  margin-right: 7px;
}
.events {
  max-height: 320px;
  overflow: auto;
}
.assign .row {
  justify-content: flex-end;
}
select {
  width: 100%;
  color: var(--foreground);
  font-size: 16px;
  background: var(--card);
  padding: 6px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.confirm {
  color: var(--primary-foreground);
  background: var(--primary);
  padding: 6px 10px;
  border-radius: 8px;
}
@container (max-width:400px) {
  .body {
    padding: 12px;
  }
  .line {
    font-size: 12px;
  }
}
</style>
