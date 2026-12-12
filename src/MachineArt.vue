<script setup lang="ts">
import { useId } from "vue";

// Multiple devices (and the expanded camera) can share a page.
const id = useId();
const paint = (name: string) => "url(#" + id + "-" + name + ")";
</script>
<template>
  <svg
    viewBox="0 0 200 160"
    fill="none"
    aria-hidden="true"
    stroke-linejoin="round"
    stroke-linecap="round"
  >
    <defs>
      <linearGradient :id="id + '-steel'" x2=".18" y2="1">
        <stop stop-color="#f9fcff" />
        <stop offset=".53" stop-color="#dde6f1" />
        <stop offset="1" stop-color="#a6b5c7" />
      </linearGradient>
      <linearGradient :id="id + '-edge'" x2="1" y2=".15">
        <stop stop-color="#708598" />
        <stop offset=".28" stop-color="#b0c1d3" />
        <stop offset="1" stop-color="#7b8fa5" />
      </linearGradient>
      <linearGradient :id="id + '-body'" x2=".45" y2="1">
        <stop stop-color="#667889" />
        <stop offset=".45" stop-color="#42556a" />
        <stop offset="1" stop-color="#273649" />
      </linearGradient>
      <linearGradient :id="id + '-side'" x2=".82" y2="1">
        <stop stop-color="#45556a" />
        <stop offset="1" stop-color="#101c2e" />
      </linearGradient>
      <linearGradient :id="id + '-window'" x2=".1" y2="1">
        <stop stop-color="#0e2035" />
        <stop offset=".55" stop-color="#29435a" />
        <stop offset="1" stop-color="#0d1c2e" />
      </linearGradient>
      <linearGradient :id="id + '-gold'" x2="1" y2=".6">
        <stop stop-color="#ffdb8e" />
        <stop offset=".55" stop-color="#d69b53" />
        <stop offset="1" stop-color="#b17741" />
      </linearGradient>
      <radialGradient :id="id + '-shade'">
        <stop stop-color="#0a1838" stop-opacity=".32" />
        <stop offset=".74" stop-color="#0a1838" stop-opacity=".11" />
        <stop offset="1" stop-color="#0a1838" stop-opacity="0" />
      </radialGradient>
    </defs>
    <ellipse cx="98" cy="143" rx="94" ry="15" :fill="paint('shade')" />
    <slot :paint="paint" />
  </svg>
</template>
