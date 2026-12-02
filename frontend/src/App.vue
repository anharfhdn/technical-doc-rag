<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import ChatArea from "./components/ChatArea.vue";
import ProjectSidebar from "./components/ProjectSidebar.vue";
import { listDocuments, listProjects } from "./services/api";
import type { ByokConfig, DocumentItem, Project } from "./types/api";

const BYOK_STORAGE_KEY = "manual_rag_byok_v1";
const PROJECT_STORAGE_KEY = "manual_rag_active_project_v1";

function loadByok(): ByokConfig {
  try {
    const raw = localStorage.getItem(BYOK_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<ByokConfig>;
      return {
        preset: parsed.preset || "deepseek",
        baseUrl: parsed.baseUrl ?? "https://api.deepseek.com",
        apiKey: parsed.apiKey ?? "",
        model: parsed.model ?? "deepseek-chat",
      };
    }
  } catch {
    // ignore storage errors
  }
  return {
    preset: "deepseek",
    baseUrl: "https://api.deepseek.com",
    apiKey: "",
    model: "deepseek-chat",
  };
}

const byok = ref<ByokConfig>(loadByok());
const projects = ref<Project[]>([]);
const activeProjectId = ref<string | null>(
  localStorage.getItem(PROJECT_STORAGE_KEY)
);
const documents = ref<DocumentItem[]>([]);
const selectedByProject = ref<Record<string, string[]>>({});
const knownReadyByProject = ref<Record<string, Set<string>>>({});

const activeProject = computed(
  () => projects.value.find((p) => p.id === activeProjectId.value) ?? null
);

const currentSelectedFilenames = computed<string[]>({
  get() {
    if (!activeProjectId.value) return [];
    return selectedByProject.value[activeProjectId.value] ?? [];
  },
  set(next) {
    if (!activeProjectId.value) return;
    selectedByProject.value = {
      ...selectedByProject.value,
      [activeProjectId.value]: next,
    };
  },
});

watch(
  byok,
  (val) => {
    try {
      localStorage.setItem(BYOK_STORAGE_KEY, JSON.stringify(val));
    } catch {
      // ignore
    }
  },
  { deep: true }
);

watch(activeProjectId, (val) => {
  try {
    if (val) {
      localStorage.setItem(PROJECT_STORAGE_KEY, val);
    } else {
      localStorage.removeItem(PROJECT_STORAGE_KEY);
    }
  } catch {
    // ignore
  }
});

function syncSelectedWithReadyDocs(projectId: string, docs: DocumentItem[]) {
  const readyNames = docs
    .filter((d) => d.status === "ready")
    .map((d) => d.filename);
  const readySet = new Set(readyNames);

  const prevKnown = knownReadyByProject.value[projectId];
  const prevSelected = selectedByProject.value[projectId];

  if (!prevKnown || !prevSelected) {
    selectedByProject.value = {
      ...selectedByProject.value,
      [projectId]: Array.from(readySet),
    };
  } else {
    // Keep existing user choices for known docs, auto-select newly indexed ready docs.
    const nextSelected = new Set(
      prevSelected.filter((name) => readySet.has(name))
    );
    for (const name of readySet) {
      if (!prevKnown.has(name)) {
        nextSelected.add(name);
      }
    }
    selectedByProject.value = {
      ...selectedByProject.value,
      [projectId]: Array.from(nextSelected),
    };
  }

  knownReadyByProject.value = {
    ...knownReadyByProject.value,
    [projectId]: readySet,
  };
}

async function fetchDocuments(projectId: string | null) {
  if (!projectId) {
    documents.value = [];
    return;
  }
  const docs = await listDocuments(projectId);
  if (activeProjectId.value === projectId) {
    documents.value = docs;
    syncSelectedWithReadyDocs(projectId, docs);
  }
}

watch(activeProjectId, (projectId) => {
  void fetchDocuments(projectId);
});

function onDocumentsUpdated(docs: DocumentItem[]) {
  documents.value = docs;
  if (activeProjectId.value) {
    syncSelectedWithReadyDocs(activeProjectId.value, docs);
  }
}

onMounted(async () => {
  try {
    const loaded = await listProjects();
    projects.value = loaded;
    const exists = loaded.some((p) => p.id === activeProjectId.value);
    if (!exists) {
      activeProjectId.value = loaded.length > 0 ? loaded[0].id : null;
    } else if (activeProjectId.value) {
      await fetchDocuments(activeProjectId.value);
    }
  } catch {
    // backend may still be starting
  }
});
</script>

<template>
  <div class="h-screen w-screen overflow-hidden flex flex-col md:flex-row bg-base text-ink-primary">
    <ProjectSidebar
      :projects="projects"
      :active-project-id="activeProjectId"
      :documents="documents"
      :selected-filenames="currentSelectedFilenames"
      :byok="byok"
      @select-project="activeProjectId = $event"
      @projects-updated="projects = $event"
      @documents-updated="onDocumentsUpdated"
      @update:selected-filenames="currentSelectedFilenames = $event"
      @update:byok="byok = $event"
    />

    <ChatArea
      :project="activeProject"
      :documents="documents"
      :selected-filenames="currentSelectedFilenames"
      :byok="byok"
    />
  </div>
</template>
