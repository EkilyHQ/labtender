<script setup lang="ts">
import MachineArt from "./MachineArt.vue";
</script>
<template>
  <MachineArt v-slot="{ paint }">
    <path
      d="M17 64L44 29Q47 24 55 24H164Q174 24 177 31L186 54V105Q186 110 180 114L154 127Z"
      :fill="paint('edge')"
      stroke="#a2afc1"
    />
    <path
      d="M18 63L45 28Q48 23 56 23H165Q172 23 175 30L185 51Q185 54 179 57L159 67Z"
      fill="#e7edf6"
      stroke="#c0cbd9"
    />
    <path
      d="M23 61L49 29Q51 26 58 26H164Q170 26 173 32L180 49L160 61Z"
      fill="#f3f7fc"
    />
    <path d="M39 47l12-15h105l7 15" stroke="#bac8da" />
    <path d="M107 35h45l5 13h-50z" fill="#cad6e6" />
    <path d="M109 36h42l4 10h-46z" :fill="paint('body')" />
    <path d="M114 40h19M114 43h10" stroke="#8de9ff" stroke-width="1.5" />
    <path
      d="M168 70l13-7m-13 12 13-7m-13 12 13-7m-13 12 13-7"
      stroke="#5b7492"
      stroke-width="1.5"
    />
    <rect
      x="16"
      y="60"
      width="146"
      height="68"
      rx="11"
      :fill="paint('steel')"
      stroke="#a4b3c6"
    />
    <path d="M24 62h130" stroke="#fff" stroke-width="2" />
    <path d="M29 72h18" stroke="#8c9cb1" stroke-width="2.3" />
    <circle cx="149" cy="71" r="3" fill="#3b77ef" />
    <rect x="25" y="80" width="127" height="37" rx="5" :fill="paint('body')" />
    <rect x="30" y="88" width="117" height="23" rx="3" fill="#18293f" />
    <path d="M33 98h111" stroke="#071226" stroke-width="6" />
    <path
      d="M45 97h88l12 49H28Z"
      fill="#fcfdff"
      stroke="#b6c4d5"
      stroke-width="1.8"
    />
    <path d="M48 100h82l8 38H36Z" fill="#99d6f7" />
    <path d="M39 128l26-20 17 13 12-9 30 22H37Z" fill="#5973cd" />
    <path d="M37 134l26-12 18 5 26-10 31 19v2H36Z" fill="#2866a0" />
    <path d="M36 136l17-6 17 4 21-7 31 11H36Z" fill="#46bba2" />
    <circle cx="116" cy="110" r="7" fill="#ffb44f" />
    <path d="M45 97h88l1 5H43Z" fill="#1b2c52" opacity=".22" />
  </MachineArt>
</template>
