<script setup lang="ts">
import { ref } from "vue";
import type { ByokConfig, ProviderPreset } from "../types/api";

const props = defineProps<{
  modelValue: ByokConfig;
}>();

const emit = defineEmits<{
  (e: "update:modelValue", value: ByokConfig): void;
}>();

const showKey = ref(false);

const PRESETS: Record<
  ProviderPreset,
  { label: string; baseUrl: string; defaultModel: string }
> = {
  openrouter: {
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    defaultModel: "deepseek/deepseek-chat",
  },
  deepseek: {
    label: "DeepSeek Official",
    baseUrl: "https://api.deepseek.com",
    defaultModel: "deepseek-chat",
  },
  openai: {
    label: "OpenAI Official",
    baseUrl: "https://api.openai.com/v1",
    defaultModel: "gpt-4o-mini",
  },
  custom: {
    label: "Custom",
    baseUrl: "",
    defaultModel: "",
  },
};

function updateField<K extends keyof ByokConfig>(key: K, value: ByokConfig[K]) {
  emit("update:modelValue", {
    ...props.modelValue,
    [key]: value,
  });
}

function onPresetChange(preset: ProviderPreset) {
  const cfg = PRESETS[preset];
  emit("update:modelValue", {
    ...props.modelValue,
    preset,
    baseUrl: preset === "custom" ? props.modelValue.baseUrl : cfg.baseUrl,
    model:
      preset === "custom"
        ? props.modelValue.model
        : cfg.defaultModel || props.modelValue.model,
  });
}
</script>

<template>
  <section class="border-t border-border bg-base p-4 space-y-3">
    <div class="flex items-center justify-between">
      <h2 class="text-xs font-medium uppercase tracking-wider text-ink-secondary">
        BYOK Credentials
      </h2>
      <span class="font-mono text-xs text-ink-tertiary">
        {{ modelValue.apiKey.trim() ? "key:set" : "key:missing" }}
      </span>
    </div>

    <div class="grid grid-cols-2 gap-1.5">
      <button
        v-for="(meta, key) in PRESETS"
        :key="key"
        type="button"
        @click="onPresetChange(key)"
        class="px-2.5 py-1.5 rounded-md text-xs font-medium border transition-colors text-left truncate"
        :class="
          modelValue.preset === key
            ? 'border-accent bg-surface text-ink-primary'
            : 'border-border bg-base text-ink-secondary hover:text-ink-primary'
        "
      >
        {{ meta.label }}
      </button>
    </div>

    <div class="space-y-2.5">
      <div>
        <label class="block text-xs font-medium text-ink-secondary mb-1">
          Base URL
        </label>
        <input
          type="text"
          :value="modelValue.baseUrl"
          @input="
            updateField('baseUrl', ($event.target as HTMLInputElement).value)
          "
          placeholder="https://api.openai.com/v1"
          class="w-full rounded border border-border bg-surface px-2.5 py-1.5 font-mono text-xs text-ink-primary placeholder:font-mono placeholder:text-ink-tertiary"
        />
      </div>

      <div>
        <label class="block text-xs font-medium text-ink-secondary mb-1">
          API Key
        </label>
        <div class="relative">
          <input
            :type="showKey ? 'text' : 'password'"
            :value="modelValue.apiKey"
            @input="
              updateField('apiKey', ($event.target as HTMLInputElement).value)
            "
            placeholder="sk-..."
            autocomplete="off"
            class="w-full rounded border border-border bg-surface pl-2.5 pr-12 py-1.5 font-mono text-xs text-ink-primary placeholder:font-mono placeholder:text-ink-tertiary"
          />
          <button
            type="button"
            @click="showKey = !showKey"
            class="absolute right-2 top-1/2 -translate-y-1/2 font-mono text-xs text-ink-tertiary hover:text-ink-primary"
          >
            {{ showKey ? "hide" : "show" }}
          </button>
        </div>
      </div>

      <div>
        <label class="block text-xs font-medium text-ink-secondary mb-1">
          Model Name
        </label>
        <input
          type="text"
          :value="modelValue.model"
          @input="
            updateField('model', ($event.target as HTMLInputElement).value)
          "
          placeholder="deepseek-chat"
          class="w-full rounded border border-border bg-surface px-2.5 py-1.5 font-mono text-xs text-ink-primary placeholder:font-mono placeholder:text-ink-tertiary"
        />
      </div>
    </div>

    <p class="text-xs leading-relaxed text-ink-tertiary border-t border-border pt-2.5">
      Queries are billed to your API key. Each question uses up to 2 short grading calls + 1 answer call.
    </p>
  </section>
</template>
