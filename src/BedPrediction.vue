<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ScanEye } from "lucide-vue-next";
import { bedAI, type Prediction } from "./bedAI";
import type { DatasetRow } from "./dataset";

const props = defineProps<{
  prediction?: Prediction;
  photo?: DatasetRow;
  camera?: string;
}>();
const sample = ref<Prediction | null>(null);
const result = computed(() => props.prediction || sample.value);
const reason = {
  dark: "画面偏暗",
  flat: "画面对比度不足",
  unfamiliar: "画面变化较大",
  weak: "把握不足",
  validation: "验证样本不足或曾有漏判",
  match: "",
};
watch(
  () => [props.photo?.key, props.camera],
  async (_, __, onCleanup) => {
    sample.value = null;
    const r = props.photo;
    if (!props.camera || !r?.host.local || !r.shared || r.trashed || r.excluded)
      return;
    const controller = new AbortController();
    onCleanup(() => controller.abort());
    try {
      const data = await bedAI<{ prediction: Prediction | null }>(
        controller.signal,
        { action: "predict", photo: r.id, camera: props.camera },
      );
      if (!controller.signal.aborted) sample.value = data.prediction;
    } catch {
      /* Manual labeling remains available when the optional plugin is offline. */
    }
  },
  { immediate: true },
);
</script>
<template>
  <div class="suggestion" v-if="result" :class="result.label" role="status">
    <ScanEye />
    <div>
      <strong
        >辅助判断 ·
        {{
          result.label === "occupied"
            ? "可能有残留"
            : result.label === "clear"
              ? "可能已清空"
              : "请人工判断"
        }}</strong
      >
      <span v-if="result.reason !== 'match'"> {{ reason[result.reason] }}</span>
      <span v-else-if="photo && photo.label !== 'pending'">
        {{
          photo.label === result.label ? "与标注一致" : "与标注不同，请复核"
        }}</span
      >
      <span v-else-if="!photo">仍需本人核对打印板</span>
    </div>
    <code :title="result.version">{{ result.version.slice(0, 8) }}</code>
  </div>
</template>
<style scoped>
.suggestion {
  display: flex;
  align-items: center;
  gap: 8px;
  background: var(--panel);
  border: 1px solid var(--line);
  color: var(--sub);
  margin: 8px 0 12px;
  font-size: 13px;
  padding: 10px 12px;
  border-radius: 12px;
  line-height: 1.5;
}
.suggestion strong,
.suggestion span {
  display: block;
  font-size: 13px;
  margin: 0;
}
.suggestion.occupied {
  color: var(--alert);
  background: var(--amber);
  border-color: transparent;
}
.suggestion.clear {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: transparent;
}
svg {
  width: 18px;
  height: 18px;
  flex: none;
}
code {
  margin-left: auto;
  font-size: 11px;
}
</style>
