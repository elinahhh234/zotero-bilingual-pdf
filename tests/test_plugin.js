/* 插件界面部分(plugin/bootstrap.js)的测试:node tests/test_plugin.js
   用假的 Zotero 对象,不需要打开 Zotero,1 秒内跑完。 */
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = process.env.ZT_ROOT || path.join(__dirname, "..");
const PUBLIC = fs.existsSync(path.join(ROOT, "languages.json"));  // 公开版可以选语言
const read = name => fs.readFileSync(path.join(ROOT, name), "utf8");

/* 一个最小的 Zotero。files 是插件目录下的文件;script 决定假的翻译程序输出什么 */
function load({ files = {}, script = () => ({ out: [], code: 0 }), confirm = true, removeFails = false } = {}) {
  const log = { errors: [], windows: [], calls: [], imported: [], removed: [] };
  const items = new Map();
  const base = { "config.json": JSON.stringify({ engine: "claude", claude_model: "m1", target_lang: "zh-CN" }),
    "models.json": JSON.stringify([{ group: "g", label: "M1", engine: "claude", model: "m1", efforts: ["low", "high"] },
      { group: "g", label: "O", engine: "openai", model: "o" }]),
    "journal_ranks.json": read("journal_ranks.json") };
  if (PUBLIC) for (const f of ["languages.json", "conferences.json"]) base[f] = read(f);
  const disk = { ...base, ...files };
  const name = p => p.split("\\").pop();
  let made = [];
  const reader = chunks => ({ readString: async () => chunks.shift() || "" });
  const context = {
    console, URL,
    Ci: {}, Services: { dirsvc: { get: () => ({ path: "H:" }) }, prompt: { confirm: () => (log.asked = true, confirm) } },
    PathUtils: { join: (...a) => a.join("\\"), tempDir: "T:" },
    IOUtils: {
      readUTF8: async p => { if (!(name(p) in disk)) throw new Error("no " + p); return disk[name(p)]; },
      writeUTF8: async (p, text) => { disk[name(p)] = text; },
      exists: async p => name(p) in disk,
      createUniqueDirectory: async () => "T:\\zt",
      getChildren: async () => made,
      remove: async p => { log.removed.push(p); if (removeFails) throw new Error("文件夹被占用"); },
    },
    ChromeUtils: { importESModule: () => ({ Subprocess: { call: async o => {
      log.calls.push(o);
      const r = script(o);
      made = r.made || [];
      return { stdout: reader([...r.out]), stderr: reader([r.err || ""]), wait: async () => ({ exitCode: r.code }), kill() {} };
    } } }) },
    Zotero: {
      logError: e => log.errors.push(e), getMainWindows: () => [],
      Items: { get: id => Array.isArray(id) ? id.map(i => items.get(i)) : items.get(id) },
      ItemTypes: { getName: t => t }, ItemTreeManager: { registerColumn: c => c.dataKey, unregisterColumn() {} },
      Promise: { delay: () => new Promise(() => {}) },
      ProgressWindow: class {
        constructor() {
          const w = { texts: [], error: false }; log.windows.push(w);
          this.ItemProgress = class { constructor(i, t) { w.texts.push(t); } setText(t) { w.texts.push(t); } setProgress() {} setError() { w.error = true; } };
        }
        changeHeadline() {} show() {} startCloseTimer() {}
      },
      Attachments: { importFromFile: async o => {
        const a = pdf(1000 + log.imported.length, name(o.file));
        log.imported.push({ options: o, item: a });
        return a;
      } },
    },
  };
  function pdf(id, file, parent, tags = []) {
    const a = { id, attachmentFilename: file, parentItemID: parent, libraryID: 1, fields: { title: "" }, tags: [...tags],
      get parentItem() { return parent ? items.get(parent) : false; },
      isPDFAttachment: () => true, isRegularItem: () => false, hasTag: t => a.tags.includes(t), addTag: t => a.tags.push(t),
      getField: f => a.fields[f] || "", setField: (f, v) => { a.fields[f] = v; }, saveTx: async () => {},
      getFilePathAsync: async () => "P:\\" + file, getCollections: () => [7] };
    items.set(id, a);
    return a;
  }
  function paper(id, attachments, fields = {}, type = "journalArticle") {
    const it = { id, itemTypeID: type, isPDFAttachment: () => false, isRegularItem: () => true, getField: f => fields[f] || "",
      getAttachments: () => attachments.map(a => a.id), getBestAttachments: async () => attachments };
    items.set(id, it);
    return it;
  }
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(ROOT, "plugin", "bootstrap.js"), "utf8"), context);
  context.startup({ rootURI: "x/" });
  const get = code => vm.runInContext(code, context);
  return { context, log, disk, pdf, paper, get };
}
const line = o => JSON.stringify(o) + "\n";
const ok = (file = "paper_zh-CN_dual.pdf") => () => ({ code: 0, out: [line({ type: "progress", percent: 40 }),
  line({ type: "done", path: "T:\\zt\\" + file, seconds: 12, failed: 0 })] });

test("哪些文件名算译文", () => {
  const { context: c, pdf } = load();
  for (const f of ["A - 2020 - X_zh-CN_dual.pdf", "x_de_dual.PDF", "x-zh-CN-dual.pdf", "x_translation.pdf", "Oscillators-zh-CN-translation.pdf"])
    assert.equal(c.isTranslation(pdf(1, f)), true, f);
  for (const f of ["Smith - Individual.pdf", "residual.pdf", "Gradual.pdf", "Dual-loop PLL.pdf", "Neural machine translation.pdf", "paper.pdf", ""])
    assert.equal(c.isTranslation(pdf(1, f)), false, f);
  assert.equal(c.isTranslation(pdf(1, "renamed.pdf", undefined, ["BabelDOC_translated"])), true);
});

test("选中不同东西时翻译哪个 PDF", async () => {
  const { context: c, pdf, paper } = load();
  const original = pdf(11, "Smith - Individual.pdf", 10), dual = pdf(12, "Smith_zh-CN_dual.pdf", 10);
  const item = paper(10, [dual, original]);
  assert.equal(await c.sourcePDF(item), original);
  assert.equal(await c.sourcePDF(original), original);
  assert.equal(await c.sourcePDF(dual), original, "选中译文时用原文");
  assert.equal(await c.sourcePDF(pdf(13, "alone_zh-CN_dual.pdf")), null, "单独的译文没有原文可翻");
  assert.equal(await c.sourcePDF(pdf(14, "alone.pdf")).then(a => a.id), 14);
  assert.equal(await c.sourcePDF({ isPDFAttachment: () => false, isRegularItem: () => false }), null);
});

test("翻译成功:挂到原条目下,标题紧跟原文", async () => {
  const { context: c, log, pdf, paper, get } = load({ script: ok() });
  const a = pdf(11, "paper.pdf", 10);
  a.fields.title = "Full Text PDF";
  const [added] = await c.translateItems([paper(10, [a])], null);
  assert.equal(log.imported[0].options.parentItemID, 10);
  assert.match(added.fields.title, /^Full Text PDF - .*对照$/);
  assert.ok(added.tags.includes("BabelDOC_translated"));
  assert.equal(get("statuses.get(10).state"), "done");
  assert.equal(log.calls[0].stderr, "pipe");
  assert.deepEqual(log.removed, ["T:\\zt"]);
  assert.equal(get("pending.size"), 0);
});

test("临时文件夹删不掉,不能把成功说成失败", async () => {
  const { context: c, log, pdf } = load({ script: ok(), removeFails: true });
  const [added] = await c.translateItems([pdf(11, "paper.pdf")], null);
  assert.ok(added);
  assert.equal(log.windows[0].error, false);
  assert.deepEqual([...log.imported[0].options.collections], [7]);
});

test("失败时写明原因,下一篇照常翻译", async () => {
  let n = 0;
  const { context: c, log, pdf, get } = load({ script: o => n++ ? ok()(o) :
    { code: 1, out: [line({ type: "error", message: "额度用完" })] } });
  await assert.rejects(c.translateItems([pdf(11, "a.pdf"), pdf(12, "b.pdf")], null), /额度用完/);
  await get("queue");
  assert.equal(get("statuses.get(11).state"), "failed");
  assert.equal(get("statuses.get(12).state"), "done");
  assert.match(log.windows[0].texts.at(-1), /失败:额度用完/);
});

test("程序意外退出时给出最后一行报错;消息分两截送到也认得", async () => {
  let t = load({ script: () => ({ code: 3, out: [], err: "Traceback\nImportError: x\n" }) });
  await assert.rejects(t.context.translateItems([t.pdf(1, "a.pdf")], null), /意外退出:ImportError: x/);
  const text = ok()().out.join("");
  t = load({ script: () => ({ code: 0, out: [text.slice(0, 50), text.slice(50)] }) });
  assert.equal((await t.context.translateItems([t.pdf(1, "a.pdf")], null)).length, 1);
  t = load({ script: () => ({ code: 0, out: [], made: ["T:\\zt\\a_zh-CN_dual.pdf"] }) });
  assert.equal((await t.context.translateItems([t.pdf(1, "a.pdf")], null)).length, 1, "没收到完成消息但译文已生成");
});

test("已有译文时先问,不同意就不翻", async () => {
  const { context: c, log, pdf, paper } = load({ script: ok(), confirm: false });
  const a = pdf(11, "paper.pdf", 10), old = pdf(12, "paper_zh-CN_dual.pdf", 10);
  await c.translateItems([paper(10, [a, old])], {});
  assert.equal(log.asked, true);
  assert.equal(log.calls.length, 0);
});

test("选模型:写进 config.json,不丢别的设置", async () => {
  const { context: c, disk } = load();
  const { models } = await c.modelState();
  await c.chooseModel(models[0], "high");
  assert.equal(JSON.parse(disk["config.json"]).claude_effort, "high");
  await c.chooseModel(models[1]);
  const cfg = JSON.parse(disk["config.json"]);
  assert.deepEqual([cfg.engine, cfg.openai_model, cfg.claude_model, cfg.target_lang], ["openai", "o", "m1", "zh-CN"]);
});

test("会议缩写只取原文写明的", () => {
  const { context: c } = load();
  for (const [names, doi, want] of [
    [["2024 IEEE Conference on Something (ABCD 2024)"], "", "ABCD"],
    [["Conference on Something"], "10.1109/ESSCIRC12345.2024.1", "ESSCIRC"],
    [["WXYZ '24: Proceedings"], "", "WXYZ"], [["IEEE Conference on Nothing"], "", ""], [["Part III"], "", ""]])
    assert.equal(c.conferenceAcronym(names, "", doi), want, names[0]);
});

test("数据文件和自动生成的列对得上", async () => {
  const { context: c, get, paper, log } = load();
  await new Promise(r => setTimeout(r, 50));
  assert.deepEqual(log.errors, []);
  assert.equal(get("rankColumns.length"), 2);
  const j = JSON.parse(read("journal_ranks.json")).journals.find(x => x.zone && x.if != null);
  const it = paper(1, [], { publicationTitle: j.name });
  assert.match(c.rankText(it), new RegExp(j.zone + "区"));
  assert.equal(parseFloat(c.impactFactor(it)), Number(Number(j.if).toFixed(1)));
});

if (PUBLIC) test("公开版:排队后改语言不影响这一篇;译文挂好后语言文件坏了也算成功", async () => {
  let t;
  t = load({ script: o => {
    t.disk["config.json"] = t.disk["languages.json"] = "{ broken";
    return ok("paper_de_dual.pdf")(o);
  } });
  await t.context.chooseLanguage("de");
  const [added] = await t.context.translateItems([t.pdf(1, "paper.pdf")], null);
  assert.deepEqual([...t.log.calls[0].arguments].slice(-2), ["--lang", "de"]);
  assert.ok(added.fields.title.endsWith("对照"));
  assert.equal(t.log.windows[0].error, false);
});

test("安装包和源码一致,版本号写对", () => {
  const zip = fs.readFileSync(path.join(ROOT, "bilingual-pdf.xpi"));
  for (const f of ["bootstrap.js", "manifest.json", "icon.svg"])
    assert.ok(unzip(zip, f).equals(fs.readFileSync(path.join(ROOT, "plugin", f))), f + " 和安装包里的不一样,请重新打包");
  const m = JSON.parse(read("plugin/manifest.json"));
  assert.equal(m.applications.zotero.id, "bilingual-pdf@local.zotero");
});
function unzip(buf, want) {
  const zlib = require("node:zlib");
  let at = buf.readUInt32LE(buf.lastIndexOf(Buffer.from("PK\x05\x06", "latin1")) + 16);
  while (buf.readUInt32LE(at) === 0x02014b50) {
    const size = buf.readUInt32LE(at + 20), n = buf.readUInt16LE(at + 28);
    const name = buf.toString("utf8", at + 46, at + 46 + n), local = buf.readUInt32LE(at + 42);
    if (name === want) {
      const start = local + 30 + buf.readUInt16LE(local + 26) + buf.readUInt16LE(local + 28), data = buf.subarray(start, start + size);
      return buf.readUInt16LE(at + 10) ? zlib.inflateRawSync(data) : data;
    }
    at += 46 + n + buf.readUInt16LE(at + 30) + buf.readUInt16LE(at + 32);
  }
  throw new Error("安装包里没有 " + want);
}
