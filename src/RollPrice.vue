<script setup lang="ts">
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { ref, watch, onMounted, onBeforeUnmount } from "vue";
const props = defineProps<{ id: string; locked?: boolean }>();
const emit = defineEmits<{ saved: [pricePerGram: number | null] }>();
const price = ref<number | string>(""),
  grams = ref<number | string>(1000),
  busy = ref(false),
  saving = ref(false),
  ready = ref(false),
  verify = ref(false),
  message = ref("");
let generation = 0,
  retired = false,
  revision = "",
  dirty = false,
  timer = 0;
function markDirty() {
  dirty = true;
  message.value = "";
}
async function request(save = false) {
  if (
    retired ||
    busy.value ||
    props.locked ||
    (save && (!ready.value || verify.value))
  )
    return;
  const started = generation;
  saving.value = save;
  busy.value = true;
  try {
    const r = await fetch(
      "/manage/material-prices" +
        (save ? "" : "?spool=" + encodeURIComponent(props.id)),
      save
        ? {
            method: "POST",
            headers: {
              "X-Labtender": "manage",
              "Content-Type": "application/json",
            },
            body: JSON.stringify({
              id: props.id,
              rollPrice: price.value === "" ? null : Number(price.value),
              netGrams: Number(grams.value),
              revision,
            }),
          }
        : { cache: "no-store", signal: AbortSignal.timeout(6500) },
    );
    if (r.status === 401 || r.status === 403) {
      message.value = "没有修改价格的权限";
      ready.value = false;
      return;
    }
    if (r.status === 409) {
      message.value = "价格已变动或无法保存，请重新打开核对";
      ready.value = false;
      return;
    }
    if (!r.ok) throw Error();
    const result = await r.json();
    if (typeof result.revision !== "string") throw Error();
    if (!save && (props.locked || started !== generation)) return;
    if (!save) verify.value = false;
    if (!save && dirty) {
      if (result.revision !== revision) {
        message.value = "其他成员已改价，请重新打开核对";
        ready.value = false;
      }
      return;
    }
    if (!ready.value || save || revision !== result.revision) {
      message.value = save
        ? result.amount === null
          ? "已清除"
          : "已保存"
        : "";
      revision = result.revision;
      grams.value = result.netGrams ?? 1000;
      price.value = result.rollPrice ?? result.amount ?? "";
      if (save)
        emit("saved", result.amount == null ? null : result.amount / 1000);
      dirty = false;
      ready.value = true;
    }
  } catch {
    if (save) {
      message.value = "未确认保存，请重新打开核对";
      ready.value = false;
    } else if (!ready.value && !props.locked && !dirty) {
      message.value = "暂时无法读取价格";
    }
  } finally {
    saving.value = false;
    busy.value = false;
    // A read that started before disconnection cannot authorize the draft.
    // If it blocked the reconnect check, do that check now, never a write.
    if (started !== generation && !props.locked && !retired) void request();
  }
}
watch(
  () => props.locked,
  (locked) => {
    generation++;
    verify.value = true;
    if (!locked) void request();
  },
);
onMounted(() => {
  request();
  timer = window.setInterval(() => {
    if (!document.hidden) request();
  }, 8000);
});
onBeforeUnmount(() => {
  retired = true;
  clearInterval(timer);
});
</script>
<template>
  <form @submit.prevent="request(true)">
    <label>
      每卷价格（元）
      <Input
        v-model.number="price"
        type="number"
        min="0"
        :max="Number(grams) * 100"
        step="any"
        :disabled="!ready || saving || locked"
        @input="markDirty"
      />
    </label>
    <label>
      每卷净重（克）
      <Input
        v-model.number="grams"
        type="number"
        min="1"
        max="100000"
        step="1"
        required
        :disabled="!ready || saving || locked"
        @input="markDirty"
      />
    </label>
    <Button type="submit" :disabled="!ready || busy || locked || verify"
      >保存</Button
    >
    <small
      >留空保存可清除价格。{{
        message || (verify && !locked && !busy ? "核对最新价格后才能保存" : "")
      }}</small
    >
  </form>
</template>
<style scoped>
form {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: end;
  padding: 14px 0;
}
label,
small {
  color: var(--muted-foreground);
  font-size: 12px;
}
label {
  flex: 1;
  min-width: 125px;
}
small {
  width: 100%;
}
input {
  display: block;
  margin-top: 6px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  width: 100%;
  background: var(--card);
  color: var(--foreground);
}
button {
  background: #2456cc;
  color: white;
  border-radius: 8px;
  padding: 9px 16px;
}
</style>
