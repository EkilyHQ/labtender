<script setup lang="ts">
import { computed, ref, watch } from "vue";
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
function apply(brand: Brand) {
  saved.value = brand;
  name.value = brand.name;
  logo.value = brand.logo;
  pixels.value = undefined;
}
async function load() {
  try {
    const r = await fetch("/manage/branding");
    if (!r.ok) throw Error();
    apply(await r.json());
  } catch {
    error.value = "无法读取看板外观";
  }
}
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
      <button
        type="button"
        :disabled="busy || !saved"
        class="pick"
        @click="file?.click()"
      >
        <ImagePlus />更换 Logo
      </button>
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
  margin-bottom: var(--gap);
}
button {
  display: flex;
  align-items: center;
  gap: 6px;
  justify-content: center;
  font-weight: 550;
  color: var(--green);
  white-space: nowrap;
}
button:disabled {
  opacity: 0.55;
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
  grid-template-columns: minmax(170px, 25%) auto minmax(210px, 1fr) auto;
  gap: 16px;
  align-items: center;
  margin-top: 15px;
}
.preview {
  display: flex;
  align-items: center;
  padding: 12px 14px;
  gap: 10px;
  border-radius: 10px;
  background: #112f2d;
  color: white;
  font-size: 18px;
  min-width: 0;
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
  display: flex;
  align-items: center;
  gap: 10px;
  white-space: nowrap;
  font-size: 13px;
  color: var(--sub);
}
input[type="text"],
input:not([type]) {
  background: var(--bg);
  color: var(--ink);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 9px 11px;
  min-width: 0;
  flex: 1;
  font-size: 15px;
}
.save,
.pick {
  padding: 9px 14px;
  border-radius: 7px;
}
.pick {
  border: 1px solid var(--line);
}
.save {
  background: #17614f;
  color: white;
}
p {
  margin-bottom: 0;
  color: var(--green);
}
.error {
  color: var(--alert);
}
@media (max-width: 1140px) {
  form {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 12px;
  }
  label {
    display: grid;
    grid-template-columns: 1fr;
  }
  input:not([type]) {
    width: 100%;
    font-size: 16px;
  }
  .save {
    align-self: end;
  }
}
@media (max-width: 450px) {
  .preview {
    font-size: 15px;
    padding: 9px;
    gap: 6px;
  }
  .pick,
  .save {
    padding: 8px 10px;
    font-size: 13px;
  }
}
</style>
