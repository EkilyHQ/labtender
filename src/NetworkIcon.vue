<script setup lang="ts">
import { Activity } from "lucide-vue-next";
import PrinterArt from "./PrinterArt.vue";
import CncArt from "./CncArt.vue";
import PhotoArt from "./PhotoArt.vue";
import type { MappedDevice, Host } from "./topology";
defineProps<{
  device?: MappedDevice;
  platform?: Host["platform"];
  relay?: boolean;
}>();
</script>

<template>
  <svg v-if="relay" viewBox="0 0 60 60" fill="currentColor" aria-hidden="true">
    <circle
      v-for="i in 9"
      :key="i"
      :cx="14 + 16 * ((i - 1) % 3)"
      :cy="14 + 16 * Math.floor((i - 1) / 3)"
      r="6.4"
      :opacity="[4, 5, 6, 8].includes(i) ? 1 : 0.24"
    />
  </svg>
  <template v-else-if="device">
    <PrinterArt v-if="device.kind === '3d'" :open-frame="device.openFrame" />
    <PhotoArt v-else-if="device.kind === 'photo'" />
    <CncArt v-else-if="device.kind === 'cnc'" />
    <Activity class="sensor" v-else aria-hidden="true" />
  </template>
  <svg
    v-else-if="platform === 'pi'"
    viewBox="0 0 92 78"
    fill="none"
    aria-hidden="true"
    stroke-linejoin="round"
  >
    <path d="M7 45 39 17 84 31v7L51 67a5 5 0 0 1-5 1L7 54Z" fill="#106252" />
    <path
      d="M7 45 40 16a5 5 0 0 1 5-1l39 13-34 32a5 5 0 0 1-5 1L8 49q-3-1-1-4Z"
      fill="#22a374"
    />
    <path
      d="m39 19 21 6m-33 9 10 3 16-14M11 46l9 3 12-10m-3 14 13-12 22 7"
      stroke="#89d59a"
      stroke-width="1.6"
    />
    <path d="m13 39 24-22m-21 24 24-22" stroke="#293b44" stroke-width="4" />
    <path
      d="m13 37 24-22m-21 24 24-22"
      stroke="#ffd77a"
      stroke-width="2.2"
      stroke-dasharray="1.5 2"
    />
    <path d="m29 35 11-10 14 5v4L43 44l-14-5Z" fill="#162e43" />
    <path d="m29 35 11-10 14 5-11 10Z" fill="#34495c" />
    <path d="m28 47 5-5 7 2-5 6Zm13-25 4-4 7 2-4 4Z" fill="#26384b" />
    <g
      v-for="i in 2"
      :key="i"
      :transform="'translate(' + (i - 1) * 14 + ' ' + (1 - i) * 13 + ')'"
    >
      <path d="M43 40v15l15 5 11-10V35l-15-5Z" fill="#9cabb6" />
      <path d="m43 40 11-10 15 5-11 10Z" fill="#e3edf2" stroke="#b9cbd5" />
      <path d="M58 45v15l11-10V35Z" fill="#64768c" />
      <path d="m60 47 7-7m-7 13 7-7" stroke="#1f3047" stroke-width="3.5" />
    </g>
    <path d="m12 47 7-7 10 3v10l-7 7-10-4Z" fill="#879aae" />
    <path d="m12 47 7-7 10 3-7 7Z" fill="#dceaf2" />
    <path d="m14 51 6 2v4l-6-2Z" fill="#26394b" />
    <circle cx="39" cy="55" r="2.2" fill="#ffe694" />
  </svg>
  <svg
    v-else-if="platform === 'pc'"
    viewBox="0 0 84 76"
    fill="none"
    aria-hidden="true"
  >
    <path d="M36 46h12l2 14 10 3v4H24v-4l10-3Z" fill="#8499ae" />
    <path d="M35 55h14l1 5 10 3H24l10-3Z" fill="#c4d4e2" />
    <rect x="6" y="9" width="72" height="46" rx="5" fill="#2a405d" />
    <rect x="10" y="13" width="64" height="36" rx="2" fill="#387bdc" />
    <path d="m10 46 33-33h24L31 49H10Z" fill="#5ca6fa" />
    <path d="M24 49q25-22 50-25v25Z" fill="#2256b5" />
    <path d="M47 49q13-12 27-14v14Z" fill="#488eee" />
    <circle cx="42" cy="52" r="1.2" fill="white" />
  </svg>
  <svg v-else viewBox="0 0 80 74" fill="none" aria-hidden="true">
    <g v-for="i in 2" :key="i" :transform="'translate(0 ' + (i - 1) * 24 + ')'">
      <rect x="8" y="14" width="64" height="22" rx="5" fill="#324d69" />
      <rect x="9" y="12" width="62" height="20" rx="4" fill="#6685a5" />
      <rect x="15" y="18" width="30" height="8" rx="2" fill="#243856" />
      <path d="M21 20v4m5-4v4m5-4v4m5-4v4" stroke="#9bafc7" stroke-width="2" />
      <circle cx="55" cy="22" r="2.6" fill="#bbffda" />
      <circle cx="63" cy="22" r="2.6" fill="#f9cd76" />
    </g>
  </svg>
</template>
