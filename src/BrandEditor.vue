<script setup lang="ts">
import { computed, ref, watch, onUnmounted } from "vue";
import { ImagePlus, RotateCcw } from "lucide-vue-next";
type Brand = { name: string; logo: string | null; revision: string };
const saved = ref<Brand>(),
  name = ref(""),
  logo = ref<string | null>(null);
const pixels = ref<string | null>(),
  busy = ref(false),
  message = ref(""),
  error = ref("");
const file = ref<HTMLInputElement>();
const dirty = computed(
  () =>
    saved.value &&
    (name.value.trim() !== saved.value.name || logo.value !== saved.value.logo),
);
watch(
  [logo, name],
  () => {
    message.value = "";
    error.value = "";
  },
  { flush: "sync" },
);
const emit = defineEmits<{ name: [value: string] }>();
const props = defineProps<{ embedded?: boolean }>();
function apply(brand: Brand) {
  if (!props.embedded) {
    const icon = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
    if (icon) icon.href = brand.logo || "/mark.svg";
  }
  emit("name", brand.name);
  saved.value = brand;
  name.value = brand.name;
  logo.value = brand.logo;
  pixels.value = undefined;
}
async function load() {
  try {
    const r = await fetch("/manage/branding");
    if (!r.ok) throw Error();
    const brand = await r.json();
    if (!dirty.value && !busy.value && brand.revision !== saved.value?.revision) apply(brand);
  } catch {
    error.value = "无法读取看板外观";
  }
}
function sync(event: Event) {
  if (!dirty.value && !busy.value) apply((event as CustomEvent<Brand>).detail);
}
window.addEventListener("brand-sync", sync);
const timer = props.embedded ? undefined : window.setInterval(load, 15000);
onUnmounted(() => {
  clearInterval(timer);
  window.removeEventListener("brand-sync", sync);
});
load();
function reset() {
  name.value = "Labtender";
  logo.value = null;
  pixels.value = null;
}
async function upload() {
  const image = file.value?.files?.[0];
  if (!image || !file.value) return;
  file.value.value = "";
  error.value = message.value = "";
  if (
    !["image/png", "image/jpeg", "image/webp", "image/svg+xml"].includes(
      image.type,
    ) ||
    image.size > 5 * 1024 * 1024
  ) {
    error.value = "请选择不超过 5 MB 的 PNG、JPG、WebP 或 SVG 图片";
    return;
  }
  busy.value = true;
  const url = URL.createObjectURL(image);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    if (!img.naturalWidth || !img.naturalHeight) throw Error();
    const c = document.createElement("canvas");
    c.width = c.height = 128;
    const ctx = c.getContext("2d")!;
    const scale = 128 / Math.max(img.naturalWidth, img.naturalHeight);
    const w = img.naturalWidth * scale,
      h = img.naturalHeight * scale;
    ctx.drawImage(img, (128 - w) / 2, (128 - h) / 2, w, h);
    const data = ctx.getImageData(0, 0, 128, 128).data;
    if (!data.some((v, i) => i % 4 === 3 && v)) throw Error();
    const raw = btoa(Array.from(data, (v) => String.fromCharCode(v)).join(""));
    logo.value = c.toDataURL("image/png");
    pixels.value = raw;
  } catch {
    error.value = "图片无法读取，请换一张图片";
  } finally {
    URL.revokeObjectURL(url);
    busy.value = false;
  }
}
async function save() {
  if (!dirty.value || !saved.value || !name.value.trim() || busy.value) return;
  busy.value = true;
  error.value = message.value = "";
  try {
    const r = await fetch("/manage/branding", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({
        revision: saved.value.revision,
        name: name.value.trim(),
        pixels: pixels.value,
      }),
    });
    const b = await r.json();
    if (!r.ok) throw Error(b.detail);
    apply(b);
    window.dispatchEvent(new CustomEvent("brand-saved", { detail: b }));
    message.value = "看板外观已保存";
  } catch (e) {
    error.value = (e as Error).message || "保存失败，请重试";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="appearance">
    <div class="row">
      <h3>看板外观</h3>
      <button class="push reset" :disabled="busy || !saved" @click="reset">
        <RotateCcw />恢复默认
      </button>
    </div>
    <p>名称和 Logo 会自动同步到工作室内已配对的主机。离线主机重连后更新，主机名和地点保持不变。</p>
    <form @submit.prevent="save">
      <div class="preview">
        <img :src="logo || '/mark.svg'" alt="Logo 预览" /><b>{{
          name.trim() || "看板名称"
        }}</b>
      </div>
      <input
        ref="file"
        type="file"
        accept="image/png,image/jpeg,image/webp,image/svg+xml"
        hidden
        @change="upload"
      />
      <div class="logo-controls">
        <button
          type="button"
          :disabled="busy || !saved"
          class="pick"
          @click="file?.click()"
        >
          <ImagePlus />更换 Logo
        </button>
        <span>PNG、JPG、WebP 或 SVG，最大 5 MB</span>
      </div>
      <label
        >看板名称<input
          v-model="name"
          maxlength="32"
          placeholder="Labtender"
          required
          :disabled="busy || !saved"
      /></label>
      <button class="save" :disabled="busy || !dirty || !name.trim()">
        {{ busy ? "处理中…" : "保存外观" }}
      </button>
    </form>
    <p role="alert" class="error" v-if="error">
      {{ error }} <button v-if="!saved" @click="load">重试</button>
    </p>
    <p v-if="message" role="status">{{ message }}</p>
  </section>
</template>
<style scoped>
.appearance {
  padding: clamp(16px, 2.2vw, 32px);
}
h3 {
  font-size: 17px;
}
button {
  display: flex;
  align-items: center;
  gap: 6px;
  justify-content: center;
  font-weight: 550;
  color: var(--accent);
  min-height: 38px;
}
.reset {
  font-size: 13px;
  color: var(--sub);
}
.reset svg {
  width: 14px;
}
form {
  display: grid;
  grid-template-columns: minmax(0, 37%) minmax(0, 1fr);
  gap: 16px 38px;
  margin-top: 20px;
}
.preview {
  grid-row: 1/4;
  background: var(--rail-bg);
  color: white;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  min-height: 140px;
  padding: 22px;
  border-radius: 13px;
  font-size: 22px;
  letter-spacing: -0.6px;
}
.preview b {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
img {
  width: 32px;
  height: 32px;
  object-fit: contain;
}
label {
  grid-row: 1;
  grid-column: 2;
  display: grid;
  gap: 7px;
  font-size: 13px;
}
input {
  width: 100%;
  min-width: 0;

  padding: 9px 11px;
  font-size: 16px;
}
.pick,
.save {
  padding: 8px 14px;
  border-radius: var(--control-radius);
  justify-self: start;
}
.pick {
  border: 1px solid var(--field-line);
}
.pick:hover {
  background: var(--accent-soft);
}
.save {
  justify-self: end;
}
.logo-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  color: var(--sub);
  font-size: 12px;
}
.logo-controls button {
  font-size: 14px;
}
p {
  margin: 4px 0 0;
  color: var(--sub);
  font-size: 13px;
}
[role="status"] {
  color: var(--positive);
}
.error {
  color: var(--alert);
}
@media (max-width: 740px) {
  form {
    display: flex;
    flex-direction: column;
  }
  .preview {
    min-height: 100px;
  }
}
</style>
