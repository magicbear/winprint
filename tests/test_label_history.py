import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for JavaScript history tests")
def test_label_history_undo_redo_merge_cap_and_saved_point():
    module_path = Path(__file__).resolve().parents[1] / "web" / "label-history.js"
    script = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const { LabelHistory, createSnapshot } = await import(pathToFileURL(process.argv[1]).href);

const makeLabel = (x, text = "标题", extras = []) => ({
  version: 1,
  name: "测试标签",
  width_mm: 50,
  height_mm: 30,
  dpi: 300,
  background: "#ffffff",
  elements: [
    { id: "e1", type: "text", x_mm: x, y_mm: 4, w_mm: 20, h_mm: 8, text, font_size_pt: 12 },
    ...extras,
  ],
});

// 1. 基本推入、复原、重做与深拷贝隔离
const h = new LabelHistory({ maxSteps: 100 });
const s0 = createSnapshot({ label: makeLabel(4), selectedId: "e1", groups: [], variables: { a: "1" } });
h.reset(s0, { saved: true });
assert.equal(h.canUndo(), false);
assert.equal(h.canRedo(), false);
assert.equal(h.isAtSavedPoint(), true);

// 修改外部对象不应污染历史
s0.label.elements[0].x_mm = 999;

h.push(createSnapshot({ label: makeLabel(10), selectedId: "e1" }));
assert.equal(h.canUndo(), true);
assert.equal(h.canRedo(), false);
assert.equal(h.isAtSavedPoint(), false);

// 重复推入相同快照应去重（不增步数）
const dup = h.push(createSnapshot({ label: makeLabel(10), selectedId: "e1" }));
assert.equal(dup.pushed, false);
assert.equal(h.undoCount(), 1);

const back = h.undo();
assert.equal(back.label.elements[0].x_mm, 4);
assert.equal(back.selectedId, "e1");
assert.equal(h.isAtSavedPoint(), true);
assert.equal(h.canRedo(), true);

const fwd = h.redo();
assert.equal(fwd.label.elements[0].x_mm, 10);
assert.equal(h.isAtSavedPoint(), false);

// 2. 新操作清空重做栈
h.undo();
h.push(createSnapshot({ label: makeLabel(16), selectedId: "e1" }));
assert.equal(h.canRedo(), false);
assert.equal(h.undoCount(), 1);

// 3. 连续按键/输入合并（500ms 内）+ 超时或 commitMerge 断开
const t0 = 10_000;
h.push(createSnapshot({ label: makeLabel(17), selectedId: "e1" }), { mergeKey: "nudge:e1", mergeWindowMs: 500, now: t0 });
h.push(createSnapshot({ label: makeLabel(18), selectedId: "e1" }), { mergeKey: "nudge:e1", mergeWindowMs: 500, now: t0 + 200 });
h.push(createSnapshot({ label: makeLabel(19), selectedId: "e1" }), { mergeKey: "nudge:e1", mergeWindowMs: 500, now: t0 + 450 });
assert.equal(h.undoCount(), 2, "500ms 内连续微调应合并为一步");

// 超过 500ms 后新建一步
h.push(createSnapshot({ label: makeLabel(20), selectedId: "e1" }), { mergeKey: "nudge:e1", mergeWindowMs: 500, now: t0 + 1200 });
assert.equal(h.undoCount(), 3);

// commitMerge 后立即新起一步
h.commitMerge();
h.push(createSnapshot({ label: makeLabel(21), selectedId: "e1" }), { mergeKey: "nudge:e1", mergeWindowMs: 500, now: t0 + 1250 });
assert.equal(h.undoCount(), 4);

// 4. 成组与解组状态随快照完整恢复
const groupExtra = [
  { id: "g1", type: "icon", name: "hand", x_mm: 5, y_mm: 5, w_mm: 12, h_mm: 12 },
  { id: "g2", type: "icon", name: "prohibit", x_mm: 5, y_mm: 5, w_mm: 12, h_mm: 12 },
];
h.push(createSnapshot({ label: makeLabel(21, "标题", groupExtra), selectedId: "g2", groups: [["g1", "g2"]] }));
h.push(createSnapshot({ label: makeLabel(21, "标题", groupExtra), selectedId: "g2", groups: [] }));
const restoredGroup = h.undo();
assert.deepEqual(restoredGroup.groups, [["g1", "g2"]]);
const reUngrouped = h.redo();
assert.deepEqual(reUngrouped.groups, []);

// 5. 标记保存点并在复原回到保存点时识别为未修改
h.markSaved();
assert.equal(h.isAtSavedPoint(), true);
h.push(createSnapshot({ label: makeLabel(25), selectedId: "e1" }));
assert.equal(h.isAtSavedPoint(), false);
h.undo();
assert.equal(h.isAtSavedPoint(), true);

// 6. 100 步历史上限
const capped = new LabelHistory({ maxSteps: 100 });
capped.reset(createSnapshot({ label: makeLabel(0), selectedId: "e1" }));
for (let i = 1; i <= 125; i += 1) {
  capped.push(createSnapshot({ label: makeLabel(i), selectedId: "e1" }));
}
assert.equal(capped.undoCount(), 100);
assert.equal(capped.stack.length, 101);
let last = null;
while (capped.canUndo()) {
  last = capped.undo();
}
assert.equal(last.label.elements[0].x_mm, 25);

// 7. 大型内嵌图像不复制进每一步的指纹，不同图像仍是不同历史。
const imageA = "data:image/png;base64," + "A".repeat(4_000_000);
const imageB = "data:image/png;base64," + "B".repeat(4_000_000);
const withImage = (src, x = 0) => ({
  ...makeLabel(x), elements: [{ id: "image", type: "image", src, x_mm: x }],
});
const images = new LabelHistory({ maxBytes: 64 * 1024 * 1024 });
const imageSnapshot = createSnapshot({ label: withImage(imageA) });
assert.ok(imageSnapshot.fingerprint.length < 1000);
images.reset(imageSnapshot);
images.push(createSnapshot({ label: withImage(imageB) }));
assert.equal(images.undoCount(), 1);
assert.equal(images.undo().label.elements[0].src, imageA);
assert.equal(images.redo().label.elements[0].src, imageB);

const limited = new LabelHistory({ maxBytes: 5_000_000 });
const oneMeg = ch => "data:image/png;base64," + ch.repeat(1_000_000);
limited.reset(createSnapshot({ label: withImage(oneMeg("A")) }));
limited.push(createSnapshot({ label: withImage(oneMeg("B")) }));
assert.equal(limited.undoCount(), 1);
const trim = limited.push(createSnapshot({ label: withImage(oneMeg("C")) }));
assert.equal(trim.trimmedForMemory, true);
assert.equal(limited.undoCount(), 1);

// 8. 保存请求期间继续编辑，保存点仍为请求发起时的内容。
const pending = new LabelHistory();
pending.reset(createSnapshot({ label: makeLabel(0) }));
pending.push(createSnapshot({ label: makeLabel(1) }));
const savedSnapshot = pending.stack[pending.index];
pending.push(createSnapshot({ label: makeLabel(2) }));
pending.markSaved(savedSnapshot);
assert.equal(pending.isAtSavedPoint(), false);
pending.undo();
assert.equal(pending.isAtSavedPoint(), true);

// 9. 批量变量及模式可分别复原。
const batch = new LabelHistory();
batch.reset(createSnapshot({ label: makeLabel(0) }));
batch.push(createSnapshot({ label: makeLabel(0), dataMode: "batch" }));
batch.push(createSnapshot({ label: makeLabel(0), dataMode: "batch", batchText: "name\n甲" }));
assert.equal(batch.undo().batchText, "");
assert.equal(batch.undo().dataMode, "single");
assert.equal(batch.redo().dataMode, "batch");
"""
    subprocess.run(["node", "--input-type=module", "-e", script, str(module_path)], check=True)
