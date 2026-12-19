// WinPrint 标签编辑器复原/重做历史管理器（纯快照模式，零依赖 ES Module）

export const DEFAULT_MAX_HISTORY_STEPS = 100;
export const DEFAULT_MAX_HISTORY_BYTES = 16 * 1024 * 1024;

function cloneValue(value) {
  if (Array.isArray(value)) return value.map(cloneValue);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, cloneValue(item)]));
  }
  return value;
}

function sameSnapshot(a, b) {
  return a.fingerprint === b.fingerprint &&
    a.inlineImages.length === b.inlineImages.length &&
    a.inlineImages.every((image, index) => image === b.inlineImages[index]);
}

export function normalizeGroupsList(groups) {
  if (!Array.isArray(groups)) return [];
  const seen = new Set();
  const normalized = [];
  for (const group of groups) {
    if (!Array.isArray(group)) continue;
    const ids = [...new Set(group.map((id) => String(id)).filter(Boolean))].sort();
    if (ids.length < 2) continue;
    const key = ids.join("\0");
    if (seen.has(key)) continue;
    seen.add(key);
    normalized.push(ids);
  }
  normalized.sort((a, b) => a[0].localeCompare(b[0]));
  return normalized;
}

export function createSnapshot({
  label,
  selectedId = null,
  groups = [],
  aspectLocks = {},
  variables = {},
  dataMode = "single",
  batchText = "",
} = {}) {
  const cleanLabel = cloneValue(label || {});
  const cleanGroups = normalizeGroupsList(groups);
  const cleanLocks = {};
  if (aspectLocks && typeof aspectLocks === "object") {
    for (const [k, v] of Object.entries(aspectLocks)) {
      cleanLocks[String(k)] = Boolean(v);
    }
  }
  const cleanVars = {};
  if (variables && typeof variables === "object") {
    for (const [k, v] of Object.entries(variables)) {
      cleanVars[String(k)] = v == null ? "" : String(v);
    }
  }
  const inlineImages = [];
  const fingerprint = JSON.stringify({
    label: cleanLabel,
    groups: cleanGroups,
    variables: cleanVars,
    dataMode,
    batchText,
  }, (key, value) => {
    if (key === "src" && typeof value === "string" && value.startsWith("data:")) {
      inlineImages.push(value);
      return null;
    }
    return value;
  });
  return {
    label: cleanLabel,
    selectedId: selectedId ? String(selectedId) : null,
    groups: cleanGroups,
    aspectLocks: cleanLocks,
    variables: cleanVars,
    dataMode,
    batchText,
    fingerprint,
    inlineImages,
  };
}

export class LabelHistory {
  constructor({ maxSteps = DEFAULT_MAX_HISTORY_STEPS, maxBytes = DEFAULT_MAX_HISTORY_BYTES } = {}) {
    this.maxSteps = Math.max(1, Math.floor(Number(maxSteps) || DEFAULT_MAX_HISTORY_STEPS));
    this.maxBytes = Math.max(1, Math.floor(Number(maxBytes) || DEFAULT_MAX_HISTORY_BYTES));
    this.stack = [];
    this.index = -1;
    this.savedIndex = -1;
    this.lastMergeKey = null;
    this.lastMergeTime = 0;
  }

  reset(snapshot, { saved = true } = {}) {
    const snap = snapshot?.fingerprint ? cloneValue(snapshot) : createSnapshot(snapshot);
    this.stack = [snap];
    this.index = 0;
    this.savedIndex = saved ? 0 : -1;
    this.lastMergeKey = null;
    this.lastMergeTime = 0;
  }

  push(snapshot, { mergeKey = null, mergeWindowMs = 0, now = Date.now() } = {}) {
    const snap = snapshot?.fingerprint ? cloneValue(snapshot) : createSnapshot(snapshot);
    if (this.index < 0 || this.stack.length === 0) {
      this.reset(snap, { saved: false });
      return { pushed: true, merged: false };
    }

    const current = this.stack[this.index];
    if (current && sameSnapshot(current, snap)) {
      // 仅更新选中态，不产生新的历史步骤
      current.selectedId = snap.selectedId;
      current.aspectLocks = snap.aspectLocks;
      return { pushed: false, merged: false };
    }

    // 发生新分支时清空重做栈
    if (this.index < this.stack.length - 1) {
      this.stack.length = this.index + 1;
      if (this.savedIndex > this.index) {
        this.savedIndex = -1;
      }
    }

    const canMerge =
      Boolean(mergeKey) &&
      mergeKey === this.lastMergeKey &&
      mergeWindowMs > 0 &&
      now - this.lastMergeTime <= mergeWindowMs &&
      this.index > 0 &&
      this.savedIndex !== this.index;

    if (canMerge) {
      this.stack[this.index] = snap;
      // 若连续输入后又改回与上一步完全一致，直接回退该临时步
      if (this.stack[this.index - 1] && sameSnapshot(this.stack[this.index - 1], snap)) {
        this.stack.pop();
        this.index -= 1;
        this.lastMergeKey = null;
        this.lastMergeTime = 0;
        return { pushed: true, merged: true, collapsed: true };
      }
      this.lastMergeTime = now;
      return { pushed: true, merged: true, trimmedForMemory: this.trimForMemory() };
    }

    this.stack.push(snap);
    this.index += 1;

    // 历史上限：最多保留 maxSteps 步可复原（栈长度 maxSteps + 1，含初始基线）
    const maxLen = this.maxSteps + 1;
    if (this.stack.length > maxLen) {
      const drop = this.stack.length - maxLen;
      this.stack.splice(0, drop);
      this.index -= drop;
      if (this.savedIndex >= 0) {
        this.savedIndex = this.savedIndex >= drop ? this.savedIndex - drop : -1;
      }
    }

    this.lastMergeKey = mergeKey || null;
    this.lastMergeTime = mergeKey ? now : 0;
    return { pushed: true, merged: false, trimmedForMemory: this.trimForMemory() };
  }

  trimForMemory() {
    const bytesUsed = () => {
      const images = new Set();
      let bytes = 0;
      for (const snapshot of this.stack) {
        bytes += snapshot.fingerprint.length * 4;
        for (const image of snapshot.inlineImages) images.add(image);
      }
      for (const image of images) bytes += image.length * 2;
      return bytes;
    };
    let trimmed = false;
    while (this.stack.length > 1 && bytesUsed() > this.maxBytes) {
      this.stack.shift();
      this.index -= 1;
      this.savedIndex = this.savedIndex > 0 ? this.savedIndex - 1 : -1;
      trimmed = true;
    }
    return trimmed;
  }

  commitMerge() {
    this.lastMergeKey = null;
    this.lastMergeTime = 0;
  }

  canUndo() {
    return this.index > 0;
  }

  canRedo() {
    return this.index >= 0 && this.index < this.stack.length - 1;
  }

  undoCount() {
    return Math.max(0, this.index);
  }

  redoCount() {
    return this.index >= 0 ? Math.max(0, this.stack.length - 1 - this.index) : 0;
  }

  undo() {
    if (!this.canUndo()) return null;
    this.index -= 1;
    this.commitMerge();
    return cloneValue(this.stack[this.index]);
  }

  redo() {
    if (!this.canRedo()) return null;
    this.index += 1;
    this.commitMerge();
    return cloneValue(this.stack[this.index]);
  }

  markSaved(snapshot = this.stack[this.index]) {
    this.savedIndex = this.stack.indexOf(snapshot);
    this.commitMerge();
  }

  isAtSavedPoint() {
    return this.savedIndex >= 0 && this.index === this.savedIndex;
  }
}
