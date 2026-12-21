<script setup lang="ts">
import { NativeSelect } from "@/components/ui/native-select";
import { computed, ref } from "vue";
import {
  ArrowUpRight,
  BookOpen,
  ChevronDown,
  CodeXml,
  FileText,
  Info,
  Layers,
  MessageSquare,
  Package,
  Scale,
} from "@lucide/vue";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { Separator } from "@/components/ui/separator";
import type { NodeInfo } from "./topology";
import { version } from "../package.json";
import license from "../LICENSE?raw";
import notices from "../THIRD_PARTY_NOTICES.txt?raw";

const props = defineProps<{
  host?: Pick<NodeInfo, "name" | "hardware" | "version">;
  cached?: boolean;
  demo?: boolean;
}>();
const repo = "https://github.com/EkilyHQ/labtender";
const resources = [
  { label: "项目源码", path: "", icon: CodeXml },
  { label: "版本发布", path: "/releases", icon: Package },
  { label: "使用文档", path: "#readme", icon: BookOpen },
  { label: "问题反馈", path: "/issues", icon: MessageSquare },
];
const details = computed(() => [
  ["前端版本", "v" + version],
  [
    props.cached && props.host?.version ? "上次记录的服务版本" : "服务版本",
    props.host?.version ? "v" + props.host.version : "暂未获取",
  ],
  ["当前主机", props.host?.name || "暂未获取"],
  [
    "运行环境",
    [props.host?.hardware?.os, props.host?.hardware?.arch]
      .filter(Boolean)
      .join(" · ") || "暂未获取",
  ],
]);
// Each section is also readable as plain text in the distributed notices file.
const libraries = notices
  .trim()
  .split(/^## /m)
  .filter(Boolean)
  .map((section) => {
    const end = section.indexOf("\n");
    return {
      name: section.slice(0, end).trim(),
      text: section.slice(end + 1).trim(),
    };
  });
const selected = ref(0);
const documents = [
  {
    title: "MIT 许可协议",
    description: license
      .split("\n")
      .find((line) => line.startsWith("Copyright")),
    text: license,
    icon: FileText,
  },
  {
    title: "第三方开源声明",
    description: libraries.length + " 组组件与许可",
    icon: Layers,
  },
];
const opened = ref<string>();
</script>

<template>
  <div
    class="@container/about grid min-w-0 gap-gutter"
    role="region"
    aria-label="关于 Labtender"
  >
    <Card size="panel" class="relative isolate overflow-hidden p-5 sm:p-7">
      <div
        aria-hidden="true"
        class="absolute inset-0 -z-10 bg-linear-to-l from-accent to-transparent"
      ></div>
      <div class="flex flex-wrap items-center gap-4">
        <img
          src="/mark.svg"
          alt=""
          width="66"
          height="66"
          class="size-14 drop-shadow-sm sm:size-16"
        />
        <div class="min-w-0">
          <h2
            class="m-0 flex flex-wrap items-center gap-2 text-2xl font-semibold tracking-tight sm:text-3xl"
          >
            Labtender
            <Badge variant="secondary" class="tabular-nums"
              >v{{ version }}</Badge
            >
          </h2>
          <p class="mt-1 mb-0 text-sm text-muted-foreground">
            Ekily · 实验室设备看板
          </p>
        </div>
      </div>
      <p class="mt-5 mb-0 max-w-2xl text-sm leading-6">
        连接工作室里的打印机、数控机床和其他设备，查看实时状态，管理任务、耗材与文件。
      </p>
    </Card>

    <div
      class="grid min-w-0 gap-gutter @[44rem]/about:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]"
    >
      <Card class="gap-4 compact:py-4">
        <CardHeader class="compact:px-4">
          <CardTitle
            class="flex items-center gap-2"
            role="heading"
            aria-level="3"
          >
            <Info aria-hidden="true" class="text-accent-foreground" />软件信息
            <Badge v-if="demo" variant="warning" class="ml-auto"
              >模拟数据</Badge
            >
          </CardTitle>
        </CardHeader>
        <CardContent class="compact:px-4">
          <dl class="m-0 divide-y divide-hairline">
            <div
              v-for="[name, value] of details"
              :key="name"
              class="flex flex-wrap justify-between gap-x-3 gap-y-1 py-2.5 first:pt-0 last:pb-0"
            >
              <dt class="text-muted-foreground">{{ name }}</dt>
              <dd class="m-0 min-w-0 font-medium wrap-anywhere">{{ value }}</dd>
            </div>
          </dl>
          <Alert
            v-if="!cached && host?.version && host.version !== version"
            role="status"
            class="mt-4 border-border bg-muted"
          >
            <Info aria-hidden="true" />
            <AlertDescription
              >服务与前端版本不同，请保存编辑内容后刷新页面。</AlertDescription
            >
          </Alert>
        </CardContent>
      </Card>

      <Card class="gap-4 compact:py-4">
        <CardHeader class="compact:px-4">
          <CardTitle
            class="flex items-center gap-2"
            role="heading"
            aria-level="3"
          >
            <CodeXml
              aria-hidden="true"
              class="text-accent-foreground"
            />项目资源
          </CardTitle>
          <CardDescription>在 GitHub 上打开</CardDescription>
        </CardHeader>
        <CardContent
          class="grid grid-cols-1 gap-2 compact:px-4 @[22rem]/about:grid-cols-2"
        >
          <Button
            v-for="item of resources"
            :key="item.path"
            as="a"
            variant="outline"
            class="min-h-11 justify-start no-underline"
            :href="repo + item.path"
            target="_blank"
            rel="noopener noreferrer"
          >
            <component
              :is="item.icon"
              class="text-accent-foreground"
              aria-hidden="true"
            />
            {{ item.label }}
            <ArrowUpRight
              class="ml-auto text-muted-foreground"
              aria-hidden="true"
            />
          </Button>
        </CardContent>
      </Card>
    </div>

    <Card class="gap-4 compact:py-4">
      <CardHeader class="compact:px-4">
        <CardTitle
          class="flex items-center gap-2"
          role="heading"
          aria-level="3"
        >
          <Scale aria-hidden="true" class="text-accent-foreground" />开源与许可
        </CardTitle>
        <CardDescription class="leading-6">
          Labtender 采用 MIT
          许可证，可使用、修改和分发。分发软件或其实质部分时，请保留版权声明和许可文本。第三方组件遵循各自的许可条款。
        </CardDescription>
      </CardHeader>
      <CardContent class="compact:px-4">
        <Collapsible
          v-for="doc in documents"
          :key="doc.title"
          :open="opened === doc.title"
          @update:open="opened = $event ? doc.title : undefined"
        >
          <Separator />
          <CollapsibleTrigger
            :aria-label="doc.title"
            class="group flex w-full items-center gap-3 rounded-md py-3 text-left hover:text-accent-foreground"
          >
            <component
              :is="doc.icon"
              class="text-muted-foreground"
              aria-hidden="true"
            />
            <span
              class="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-4 gap-y-0.5"
            >
              <span class="font-medium">{{ doc.title }}</span>
              <span class="text-xs text-muted-foreground">{{
                doc.description
              }}</span>
            </span>
            <ChevronDown
              class="text-muted-foreground transition-transform group-data-[state=open]:rotate-180"
              aria-hidden="true"
            />
          </CollapsibleTrigger>
          <CollapsibleContent>
            <label
              v-if="!doc.text"
              class="my-3 flex flex-wrap items-center gap-2 text-muted-foreground"
            >
              开源组件
              <NativeSelect
                class="h-10 max-w-full flex-auto"
                v-model="selected"
              >
                <option
                  v-for="(lib, index) of libraries"
                  :key="lib.name"
                  :value="index"
                >
                  {{ lib.name }}
                </option>
              </NativeSelect>
            </label>
            <pre
              :key="doc.text ? doc.title : selected"
              :aria-label="doc.title"
              tabindex="0"
              lang="en"
              class="my-0 mb-4 max-h-[48dvh] overflow-auto overscroll-contain rounded-md border border-border bg-muted p-4 font-mono text-2xs leading-5 whitespace-pre-wrap wrap-anywhere"
              >{{ doc.text?.trim() ?? libraries[selected].text }}</pre>
          </CollapsibleContent>
        </Collapsible>
      </CardContent>
    </Card>
  </div>
</template>
