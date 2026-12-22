<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ref, computed, onMounted, onBeforeUnmount } from "vue";
import { X, RefreshCw, Scale } from "@lucide/vue";
import RollPrice from "./RollPrice.vue";
import { manager } from "./studioRequest";
import { weight } from "./studioReport";
import { colorName, type FilamentColor } from "./filamentColors";
const props = defineProps<{
  rolls: (FilamentColor & { identified?: boolean; id: string; name: string })[];
}>();
const emit = defineEmits<{ close: [] }>();
type Row = {
  label: string;
  grams: number;
  consumed: number;
  low: number;
  high: number;
  remaining: number;
  count: number;
  exceeded: boolean;
  revision: string;
};
type Book = {
  rolls: Record<string, Row>;
  offline: number;
  omitted: number;
  unavailable: number;
  incomplete: boolean;
};
const data = ref<Book>(),
  dialog = ref<HTMLDialogElement>(),
  selected = ref(""),
  label = ref(""),
  grams = ref<number | string>(""),
  error = ref(""),
  message = ref(""),
  busy = ref(false);
const endpoint = "/manage/roll-weights";
const signal = new AbortController();
const options = computed(() => {
  const catalog = new Map<string, string>();
  for (const r of props.rolls) {
    const id = r.id.split(":").pop()!;
    if (r.identified && /^[a-f0-9]{24}$/.test(id))
      catalog.set(id, r.name + " · " + colorName(r) + " · " + id.slice(-6));
  }
  for (const [id, w] of Object.entries(data.value?.rolls || {})) {
    if (!catalog.has(id))
      catalog.set(
        id,
        w.label ? "手动卷 · " + w.label : "已登记 · " + id.slice(-6),
      );
  }
  return [...catalog].sort(
    ([a], [b]) =>
      Number(!!data.value?.rolls[b]) - Number(!!data.value?.rolls[a]),
  );
});
const row = computed(() => data.value?.rolls[selected.value]);
function choose() {
  label.value = row.value?.label || "";
  grams.value = row.value?.grams ?? "";
  message.value = error.value = "";
}
async function refresh(id = "") {
  try {
    const result = await manager<Book>(
      endpoint + "?totals=true",
      signal.signal,
    );
    if (!result.rolls) throw Error("无法读取卷重");
    data.value = result;
    selected.value = id || Object.keys(result.rolls)[0] || "";
    choose();
  } catch (e) {
    data.value = undefined;
    error.value = (e as Error).message;
  }
}
async function load() {
  if (busy.value) return;
  busy.value = true;
  await refresh();
  busy.value = false;
}
async function save() {
  if (busy.value || !data.value) return;
  busy.value = true;
  error.value = message.value = "";
  try {
    const key = selected.value;
    const name = label.value.trim().toUpperCase();
    let revision = row.value?.revision;
    if (revision === undefined) {
      const prior = await manager<{
        id: string;
        revision: string;
        registered: boolean;
      }>(
        endpoint +
          "?" +
          (key ? "spool=" + key : "label=" + encodeURIComponent(name)),
        signal.signal,
      );
      if (prior.registered) throw Error("这卷已经登记，请刷新后从列表中选择。");
      revision = prior.revision;
    }
    const amount = grams.value === "" ? null : Number(grams.value);
    const result = await manager<{ id: string }>(endpoint, signal.signal, {
      id: key,
      revision,
      label: name,
      grams: amount,
    });
    await refresh(amount === null ? "" : result.id);
    message.value =
      amount === null
        ? "已清除初始净重，保留卷价和历史关联。"
        : "已保存初始净重";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
onMounted(() => {
  dialog.value?.showModal();
  void load();
});
onBeforeUnmount(() => {
  signal.abort();
  dialog.value?.close();
});
</script>
<template>
  <dialog
    ref="dialog"
    aria-label="卷重与余量"
    @close="emit('close')"
    @click.self="dialog?.close()"
  >
    <div class="frame">
      <header>
        <h2>卷重与余量</h2>
        <Button
          variant="ghost"
          size="icon"
          class="icon"
          aria-label="关闭卷重"
          @click="dialog?.close()"
        >
          <X />
        </Button>
      </header>
      <div class="body">
        <div class="row">
          <b>工作室耗材卷</b
          ><Button
            variant="link"
            size="inline"
            class="row push"
            :disabled="busy"
            @click="load"
          >
            <RefreshCw />刷新
          </Button>
        </div>
        <p v-if="error" role="alert">{{ error }}</p>
        <p role="status" v-if="busy">正在核对工作室记录…</p>
        <p v-else-if="message" role="status" class="success">{{ message }}</p>
        <template v-if="data">
          <label
            >选择耗材卷
            <NativeSelect v-model="selected" :disabled="busy" @change="choose">
              <option value="">＋ 登记无标签卷</option>
              <option v-for="[id, name] in options" :key="id" :value="id">
                {{ name }}
              </option>
            </NativeSelect>
          </label>
          <div class="balance bg-muted rounded-lg" v-if="row">
            <div class="row">
              <Scale />预计剩余<b>{{ weight(row.remaining, true) }}</b>
            </div>
            <div class="meter overflow-hidden bg-border mx-0 my-2">
              <i
                :style="{
                  width: Math.min(100, (row.remaining / row.grams) * 100) + '%',
                }"
              />
            </div>
            <small
              >初始 {{ weight(row.grams, true) }} · {{ row.count }} 盘已用
              {{ weight(row.consumed, true) }}</small
            >
            <p v-if="row.high > row.low">
              按换卷位置估算，还剩 {{ weight(row.low, true) }} –
              {{ weight(row.high, true) }}。
            </p>
            <p v-if="!row.count">暂无可扣减的完成记录。</p>
            <p v-if="row.exceeded" role="alert">
              累计用量超过登记净重，请核对编号和初始重量。
            </p>
          </div>
          <p
            v-if="
              data.offline ||
              data.unavailable ||
              data.incomplete ||
              data.omitted
            "
            role="alert"
          >
            部分用量未计入。{{
              data.omitted ? data.omitted + " 盘供料记录不完整。" : ""
            }}{{ data.offline || data.unavailable ? "部分用量待更新。" : "" }}
          </p>
          <form @submit.prevent="save">
            <template v-if="!selected">
              <label
                >无标签卷编号<Input
                  v-model.trim="label"
                  maxlength="32"
                  required
                  pattern="[a-zA-Z0-9_\-]{1,32}"
                  placeholder="例如 PETG-07"
                  :disabled="busy"
              /></label>
              <p>
                为实物贴上唯一编号。任务完成后，在历史任务的「供料记录」中选择这卷。请勿复用旧编号。
              </p>
            </template>
            <div class="row">
              <label
                >初始净重（g）<Input
                  :disabled="busy"
                  type="number"
                  step="0.01"
                  min="0.01"
                  max="100000"
                  :required="!row"
                  v-model.number="grams"
                  placeholder="不含空盘"
              /></label>
              <Button type="submit" class="primary" :disabled="busy">
                {{ row && grams === "" ? "清除净重" : "保存净重" }}
              </Button>
            </div>
            <p>
              从开始追踪时的重量扣除可归到此卷的已完成用量。历史切片、取消任务和无法分摊的部分不扣减。估算独立于机器上报的余量。
            </p>
          </form>
          <RollPrice v-if="selected" :id="selected" :key="selected" />
        </template>
      </div>
    </div>
  </dialog>
</template>
<style scoped>
@import "./ledgerDialog.css";
.balance {
  padding: 15px;
  margin: 14px 0 0;
}
.balance .row {
  color: var(--success);
}
.balance b {
  margin-left: auto;
  font-size: 21px;
}
small {
  color: var(--muted-foreground);
}
.meter {
  height: 7px;
  border-radius: 5px;
}
.meter i {
  display: block;
  border-radius: 4px;
  height: 100%;
  background: var(--success);
}
form {
  margin-top: 14px;
}
form .row {
  align-items: flex-end;
  gap: 10px;
}
form .row label {
  min-width: 0;
  flex: 1;
}
form .row button {
  flex: none;
}
button.row {
  color: var(--accent-foreground);
  gap: 5px;
}
</style>
