<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import {
  createProject,
  deleteDocument,
  deleteProject,
  listDocuments,
  uploadDocuments,
} from "../services/api";
import type { Credential, DocumentItem, Project } from "../types/api";
import ByokSettings from "./ByokSettings.vue";

const props = defineProps<{
  projects: Project[];
  activeProjectId: string | null;
  documents: DocumentItem[];
  selectedFilenames: string[];
  credentials: Credential[];
}>();

const emit = defineEmits<{
  (e: "selectProject", projectId: string | null): void;
  (e: "projectsUpdated", projects: Project[]): void;
  (e: "documentsUpdated", documents: DocumentItem[]): void;
  (e: "update:selectedFilenames", filenames: string[]): void;
  (e: "credentialsUpdated", credentials: Credential[]): void;
}>();

const showNewProjectModal = ref(false);
const newProjectName = ref("");
const newProjectDesc = ref("");
const creatingProject = ref(false);
const uploadError = ref<string | null>(null);
const isDragging = ref(false);
const isUploading = ref(false);
const fileInputRef = ref<HTMLInputElement | null>(null);

let pollTimer: number | null = null;

const readyDocuments = computed(() =>
  props.documents.filter((d) => d.status === "ready")
);

const readyCount = computed(() => readyDocuments.value.length);

const selectedReadyCount = computed(() => {
  const readyNames = new Set(readyDocuments.value.map((d) => d.filename));
  return props.selectedFilenames.filter((name) => readyNames.has(name)).length;
});

const hasIndexingDocs = computed(() =>
  props.documents.some((d) => d.status === "indexing")
);

function stopPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
}

async function refreshDocs(projectId: string) {
  try {
    const latest = await listDocuments(projectId);
    if (props.activeProjectId === projectId) {
      emit("documentsUpdated", latest);
    }
  } catch {
    // ignore transient poll failures
  }
}

function startPolling(projectId: string) {
  if (pollTimer !== null) {
    return;
  }
  pollTimer = window.setInterval(() => {
    if (props.activeProjectId !== projectId) {
      stopPolling();
      return;
    }
    void refreshDocs(projectId);
  }, 2000);
}

watch(
  [() => props.activeProjectId, hasIndexingDocs],
  ([projectId, indexing]) => {
    if (projectId && indexing) {
      startPolling(projectId);
    } else {
      stopPolling();
    }
  },
  { immediate: true }
);

onBeforeUnmount(() => {
  stopPolling();
});

async function handleCreateProject() {
  const name = newProjectName.value.trim();
  if (!name || creatingProject.value) return;
  creatingProject.value = true;
  try {
    const created = await createProject(name, newProjectDesc.value.trim());
    emit("projectsUpdated", [...props.projects, created]);
    emit("selectProject", created.id);
    newProjectName.value = "";
    newProjectDesc.value = "";
    showNewProjectModal.value = false;
  } catch (err) {
    uploadError.value =
      err instanceof Error ? err.message : "Failed to create project.";
  } finally {
    creatingProject.value = false;
  }
}

async function handleDeleteProject() {
  if (!props.activeProjectId) return;
  const active = props.projects.find((p) => p.id === props.activeProjectId);
  const label = active ? `"${active.name}"` : "this project";
  if (
    !window.confirm(
      `Delete project ${label} and all of its manuals and chat history?`
    )
  ) {
    return;
  }
  const deletedId = props.activeProjectId;
  await deleteProject(deletedId);
  const remaining = props.projects.filter((p) => p.id !== deletedId);
  emit("projectsUpdated", remaining);
  emit("selectProject", remaining.length > 0 ? remaining[0].id : null);
}

async function handleFiles(fileList: FileList | File[]) {
  if (!props.activeProjectId) return;
  const files = Array.from(fileList);
  if (files.length === 0) return;

  uploadError.value = null;
  isUploading.value = true;
  const targetProjectId = props.activeProjectId;
  try {
    const uploaded = await uploadDocuments(targetProjectId, files);
    if (props.activeProjectId === targetProjectId) {
      emit("documentsUpdated", [...props.documents, ...uploaded]);
    }
  } catch (err) {
    uploadError.value =
      err instanceof Error ? err.message : "Failed to upload documents.";
  } finally {
    isUploading.value = false;
    if (fileInputRef.value) {
      fileInputRef.value.value = "";
    }
  }
}

function onDrop(e: DragEvent) {
  isDragging.value = false;
  if (e.dataTransfer?.files?.length) {
    void handleFiles(e.dataTransfer.files);
  }
}

function onFileInputChange(e: Event) {
  const target = e.target as HTMLInputElement;
  if (target.files?.length) {
    void handleFiles(target.files);
  }
}

function toggleFileSelection(filename: string) {
  const exists = props.selectedFilenames.includes(filename);
  if (exists) {
    emit(
      "update:selectedFilenames",
      props.selectedFilenames.filter((f) => f !== filename)
    );
  } else {
    emit("update:selectedFilenames", [...props.selectedFilenames, filename]);
  }
}

function selectAllReady() {
  emit(
    "update:selectedFilenames",
    Array.from(new Set(readyDocuments.value.map((d) => d.filename)))
  );
}

function clearSelection() {
  emit("update:selectedFilenames", []);
}

async function handleDeleteDoc(doc: DocumentItem) {
  if (!props.activeProjectId) return;
  if (!window.confirm(`Delete manual "${doc.filename}"?`)) return;
  const projectId = props.activeProjectId;
  await deleteDocument(projectId, doc.id);
  if (props.activeProjectId === projectId) {
    const remaining = props.documents.filter((d) => d.id !== doc.id);
    emit("documentsUpdated", remaining);
    const stillHasFilename = remaining.some(
      (d) => d.filename === doc.filename && d.status === "ready"
    );
    if (!stillHasFilename) {
      emit(
        "update:selectedFilenames",
        props.selectedFilenames.filter((f) => f !== doc.filename)
      );
    }
  }
}
</script>

<template>
  <aside
    class="w-full md:w-96 md:shrink-0 border-b md:border-b-0 md:border-r border-border bg-base flex flex-col max-h-96 md:max-h-screen"
  >
    <!-- Project Header & Switcher -->
    <div class="p-4 border-b border-border space-y-3">
      <div class="flex items-center justify-between">
        <div class="flex items-center gap-2">
          <svg
            class="w-4 h-4 text-ink-secondary shrink-0"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"
            />
          </svg>
          <div>
            <h1 class="text-sm font-semibold text-ink-primary leading-tight">
              Manual Assistant
            </h1>
            <p class="font-mono text-xs text-ink-tertiary">project-rag</p>
          </div>
        </div>
        <button
          type="button"
          @click="showNewProjectModal = true"
          class="px-2.5 py-1.5 rounded-md bg-ink-primary hover:bg-ink-secondary text-xs font-medium text-base transition-colors"
        >
          + New Project
        </button>
      </div>

      <div class="flex items-center gap-2">
        <select
          :value="activeProjectId ?? ''"
          @change="
            emit(
              'selectProject',
              ($event.target as HTMLSelectElement).value || null
            )
          "
          :disabled="projects.length === 0"
          class="flex-1 rounded border border-border bg-surface px-2.5 py-1.5 text-xs text-ink-primary disabled:opacity-50"
        >
          <option v-if="projects.length === 0" value="">
            No projects yet — create one
          </option>
          <option v-for="p in projects" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>

        <button
          v-if="activeProjectId"
          type="button"
          @click="handleDeleteProject"
          title="Delete project"
          class="px-2.5 py-1.5 rounded-md border border-border bg-transparent text-xs text-ink-secondary hover:text-red-400 hover:border-red-500/40 transition-colors"
        >
          Delete
        </button>
      </div>
    </div>

    <!-- Manuals List + Uploader -->
    <div class="flex-1 overflow-y-auto p-4 space-y-3">
      <div class="flex items-center justify-between">
        <h2 class="text-xs font-medium uppercase tracking-wider text-ink-secondary">
          Project Manuals
        </h2>
        <span class="font-mono text-xs text-ink-tertiary">
          {{ selectedReadyCount }}/{{ readyCount }} selected
        </span>
      </div>

      <div
        v-if="readyCount > 0"
        class="flex items-center gap-3 text-xs text-ink-secondary"
      >
        <button type="button" @click="selectAllReady" class="hover:text-ink-primary">
          Select all
        </button>
        <button type="button" @click="clearSelection" class="hover:text-ink-primary">
          Clear
        </button>
      </div>

      <!-- Dropzone -->
      <div
        v-if="activeProjectId"
        @dragover.prevent="isDragging = true"
        @dragleave.prevent="isDragging = false"
        @drop.prevent="onDrop"
        @click="fileInputRef?.click()"
        class="cursor-pointer rounded-md border border-dashed px-3 py-3 text-center transition-colors"
        :class="
          isDragging
            ? 'border-accent bg-surface'
            : 'border-border bg-surface/50 hover:border-ink-tertiary'
        "
      >
        <input
          ref="fileInputRef"
          type="file"
          multiple
          accept=".pdf,.md,.markdown"
          class="hidden"
          @change="onFileInputChange"
        />
        <p class="text-xs font-medium text-ink-primary">
          {{
            isUploading
              ? "Uploading files..."
              : "Drop PDF or Markdown manuals"
          }}
        </p>
        <p class="font-mono text-xs text-ink-tertiary mt-0.5">
          .pdf, .md
        </p>
      </div>

      <p
        v-if="uploadError"
        class="text-xs text-red-400 border border-red-500/40 bg-surface rounded-md px-2.5 py-1.5"
      >
        {{ uploadError }}
      </p>

      <!-- Document Rows -->
      <div v-if="activeProjectId && documents.length === 0" class="text-xs text-ink-tertiary py-2">
        No manuals uploaded in this project yet.
      </div>

      <ul
        v-if="activeProjectId && documents.length > 0"
        class="divide-y divide-border border-t border-b border-border"
      >
        <li
          v-for="doc in documents"
          :key="doc.id"
          class="group py-2 flex items-start gap-2.5"
        >
          <input
            type="checkbox"
            :disabled="doc.status !== 'ready'"
            :checked="
              doc.status === 'ready' && selectedFilenames.includes(doc.filename)
            "
            @change="toggleFileSelection(doc.filename)"
            class="mt-0.5 rounded border-border bg-surface text-accent disabled:opacity-40"
          />

          <div class="min-w-0 flex-1">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2 min-w-0">
                <!-- Status dot / spinner -->
                <span
                  v-if="doc.status === 'indexing'"
                  title="Indexing"
                  class="w-2.5 h-2.5 border border-ink-secondary border-t-transparent rounded-full animate-spin shrink-0"
                ></span>
                <span
                  v-else-if="doc.status === 'ready'"
                  :title="`Ready · ${doc.chunk_count} chunks`"
                  class="w-2 h-2 rounded-full bg-accent shrink-0"
                ></span>
                <span
                  v-else
                  :title="doc.error || 'Indexing failed'"
                  class="w-2 h-2 rounded-full bg-red-500 shrink-0 cursor-help"
                ></span>

                <span
                  class="font-mono text-xs text-ink-primary truncate"
                  :title="doc.filename"
                >
                  {{ doc.filename }}
                </span>
              </div>

              <button
                type="button"
                @click="handleDeleteDoc(doc)"
                title="Delete manual"
                class="opacity-0 group-hover:opacity-100 focus:opacity-100 text-ink-tertiary hover:text-red-400 shrink-0 transition-opacity p-0.5"
              >
                <svg
                  class="w-3.5 h-3.5"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.5"
                >
                  <path
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    d="M18 6 6 18M6 6l12 12"
                  />
                </svg>
              </button>
            </div>

            <p
              v-if="doc.status === 'ready'"
              class="font-mono text-xs text-ink-tertiary mt-0.5 pl-4"
            >
              {{ doc.chunk_count }} chunks
            </p>
            <p
              v-else-if="doc.status === 'indexing'"
              class="font-mono text-xs text-ink-secondary mt-0.5 pl-4"
            >
              indexing...
            </p>
            <p
              v-else-if="doc.status === 'failed' && doc.error"
              class="mt-1 pl-4 text-xs text-red-400 leading-snug"
            >
              {{ doc.error }}
            </p>
          </div>
        </li>
      </ul>
    </div>

    <!-- Embedded credential settings -->
    <ByokSettings
      :credentials="credentials"
      @credentials-updated="emit('credentialsUpdated', $event)"
    />

    <!-- New Project Modal -->
    <div
      v-if="showNewProjectModal"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4"
    >
      <div
        class="w-full max-w-md rounded-md border border-border bg-base p-5 space-y-4"
      >
        <div class="flex items-center justify-between">
          <h3 class="text-sm font-semibold text-ink-primary">
            Create New Project
          </h3>
          <button
            type="button"
            @click="showNewProjectModal = false"
            class="text-ink-tertiary hover:text-ink-primary text-sm p-1"
          >
            <svg
              class="w-4 h-4"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="1.5"
            >
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                d="M18 6 6 18M6 6l12 12"
              />
            </svg>
          </button>
        </div>

        <form @submit.prevent="handleCreateProject" class="space-y-3">
          <div>
            <label class="block text-xs font-medium text-ink-secondary mb-1">
              Project Name
            </label>
            <input
              v-model="newProjectName"
              type="text"
              required
              autofocus
              placeholder="Line B PLC & Servo Manuals"
              class="w-full rounded border border-border bg-surface px-3 py-2 text-sm text-ink-primary placeholder:text-ink-tertiary"
            />
          </div>

          <div>
            <label class="block text-xs font-medium text-ink-secondary mb-1">
              Description (optional)
            </label>
            <input
              v-model="newProjectDesc"
              type="text"
              placeholder="Hardware revisions, plant zone, etc."
              class="w-full rounded border border-border bg-surface px-3 py-2 text-sm text-ink-primary placeholder:text-ink-tertiary"
            />
          </div>

          <div class="flex justify-end gap-2 pt-2">
            <button
              type="button"
              @click="showNewProjectModal = false"
              class="px-3 py-1.5 rounded-md border border-border bg-transparent text-xs font-medium text-ink-secondary hover:text-ink-primary"
            >
              Cancel
            </button>
            <button
              type="submit"
              :disabled="creatingProject || !newProjectName.trim()"
              class="px-3 py-1.5 rounded-md bg-ink-primary hover:bg-ink-secondary text-xs font-medium text-base disabled:opacity-50"
            >
              {{ creatingProject ? "Creating..." : "Create Project" }}
            </button>
          </div>
        </form>
      </div>
    </div>
  </aside>
</template>
