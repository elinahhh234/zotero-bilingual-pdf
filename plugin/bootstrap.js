/* 右键菜单 -> translate.py -> 把对照 PDF 挂到原条目下 */
var Subprocess;
const MENU_ID = "bilingual-pdf-translate";
const MODEL_ID = "bilingual-pdf-model";
const SEPARATOR_ID = "bilingual-pdf-separator";
let queue = Promise.resolve();
let current = null;
let alive = true;
let iconURL = "";
const pending = new Set();
const statuses = new Map();  // 条目 id -> 标题后面显示的翻译进度

function install() {}
function uninstall() {}

function startup({ rootURI }) {
  alive = true;  // Zotero 停用再启用时会沿用同一份脚本变量
  iconURL = rootURI + "icon.svg";
  ({ Subprocess } = ChromeUtils.importESModule("resource://gre/modules/Subprocess.sys.mjs"));
  Zotero.BilingualPDF = { translateItems, sourcePDF, modelState, chooseModel, languageState, chooseLanguage };
  for (const win of Zotero.getMainWindows()) { addMenu(win); addBadges(win); }
  addRankColumn().catch(e => Zotero.logError(e));
}

function shutdown() {
  alive = false;
  removeRankColumn();
  statuses.clear();
  if (current) current.kill();
  delete Zotero.BilingualPDF;
  for (const win of Zotero.getMainWindows()) { removeMenu(win); removeBadges(win); }
}

function onMainWindowLoad({ window }) { addMenu(window); addBadges(window); }
function onMainWindowUnload({ window }) { removeMenu(window); }

function addMenu(win) {
  const menu = win.document.getElementById("zotero-itemmenu");
  if (!menu || win.document.getElementById(MENU_ID)) return;
  const entry = win.document.createXULElement("menuitem");
  entry.id = MENU_ID;
  entry.setAttribute("label", "翻译成左右对照 PDF");
  entry.classList.add("menuitem-iconic");
  entry.setAttribute("image", iconURL);
  entry.addEventListener("command", () => {
    translateItems(win.ZoteroPane.getSelectedItems(), win).catch(e => Zotero.logError(e));
  });
  menu.appendChild(entry);
  addModelMenu(win.document, menu);
  const separator = win.document.createXULElement("menuseparator");
  separator.id = SEPARATOR_ID;
  menu.appendChild(separator);
  // Zotero 按位置编号操作自带的菜单项,所以仍加在末尾,只用 order 显示到最上面
  for (const id of [MENU_ID, MODEL_ID, SEPARATOR_ID]) win.document.getElementById(id).style.order = "-1";
}

/* ---- 选模型、effort 和目标语言:清单在 models.json、languages.json,选择写进 config.json ---- */
function rootPath(...names) {
  return PathUtils.join(Services.dirsvc.get("Home", Ci.nsIFile).path, "ZoteroTranslate", ...names);
}

async function readJSON(name) {
  return JSON.parse((await IOUtils.readUTF8(rootPath(name))).replace(/^\uFEFF/, ""));
}

async function modelState() {
  const [cfg, models] = [await readJSON("config.json"), await readJSON("models.json")];
  const engine = cfg.engine || "codex";
  const current = models.find(m => m.engine === engine && m.model === cfg[engine + "_model"]);
  return { models, engine, current, model: cfg[engine + "_model"], effort: cfg[engine + "_effort"] || "low" };
}

async function languageState() {
  const [cfg, languages] = [await readJSON("config.json"), await readJSON("languages.json")];
  const code = cfg.target_lang || "zh-CN";
  return { languages, code, label: languages.find(l => l.code === code)?.label || code };
}

async function chooseLanguage(code) {
  const cfg = await readJSON("config.json");
  cfg.target_lang = code;
  await saveConfig(cfg);
  removeRankColumn();  // 重新注册:列名和内容随语言变
  await addRankColumn();
}

async function chooseModel(choice, effort) {
  const cfg = await readJSON("config.json");
  cfg.engine = choice.engine;
  cfg[choice.engine + "_model"] = choice.model;
  if (choice.efforts) {
    const wanted = effort || cfg[choice.engine + "_effort"];
    cfg[choice.engine + "_effort"] = choice.efforts.includes(wanted) ? wanted : choice.efforts[0];
  }
  await saveConfig(cfg);
}

async function saveConfig(cfg) {
  await IOUtils.writeUTF8(rootPath("config.json"), JSON.stringify(cfg, null, 2) + "\n",
    { tmpPath: rootPath("config.json.tmp") });
}

function addModelMenu(doc, parent) {
  const root = doc.createXULElement("menu");
  root.id = MODEL_ID;
  root.setAttribute("label", "对照翻译设置");
  root.classList.add("menu-iconic");  // 和上一项的文字对齐
  const popup = doc.createXULElement("menupopup");
  root.appendChild(popup);
  parent.appendChild(root);
  const radio = (label, checked, action) => {
    const item = doc.createXULElement("menuitem");
    item.setAttribute("type", "radio");
    item.setAttribute("label", label);
    if (checked) item.setAttribute("checked", "true");
    item.addEventListener("command", event => {
      event.stopPropagation();
      action().then(refresh).catch(fail);
    });
    popup.appendChild(item);
    return item;
  };
  const note = label => {
    const item = doc.createXULElement("menuitem");
    item.setAttribute("label", label);
    item.setAttribute("disabled", "true");
    popup.appendChild(item);
  };
  const fail = e => {
    Zotero.logError(e);
    popup.replaceChildren();
    note("读不出 config.json、models.json 或 languages.json:" + e.message);
  };
  const refresh = async () => {
    const { models, engine, current, model, effort } = await modelState();
    const language = await languageState();
    popup.replaceChildren();
    doc.getElementById(MENU_ID)?.setAttribute("label", `翻译成左右对照 PDF:${language.label}`);
    root.setAttribute("label", `对照翻译设置:${current?.label || model || engine}` +
      (engine === "openai" ? "" : `(${effort})`));
    note("翻译成");
    for (const l of language.languages) {
      radio(l.label, l.code === language.code, () => chooseLanguage(l.code)).setAttribute("name", "zt-language");
    }
    popup.appendChild(doc.createXULElement("menuseparator"));
    let group = null;
    for (const m of models) {
      if (m.group !== group) {
        if (group) popup.appendChild(doc.createXULElement("menuseparator"));
        note(group = m.group);
      }
      radio(m.label, m === current, () => chooseModel(m)).setAttribute("name", "zt-model");
    }
    if (current?.efforts) {
      popup.appendChild(doc.createXULElement("menuseparator"));
      note("effort(越高越慢、越费额度)");
      for (const e of current.efforts) {
        radio(e, e === effort, () => chooseModel(current, e)).setAttribute("name", "zt-effort");
      }
    }
  };
  popup.addEventListener("popupshowing", event => event.stopPropagation());
  root.ztRefresh = event => { if (event.target === parent) refresh().catch(fail); };
  parent.addEventListener("popupshowing", root.ztRefresh);
  refresh().catch(fail);
}

function removeMenu(win) {
  win.document.getElementById(MENU_ID)?.remove();
  win.document.getElementById(SEPARATOR_ID)?.remove();
  const root = win.document.getElementById(MODEL_ID);
  if (root) {
    root.parentNode.removeEventListener("popupshowing", root.ztRefresh);
    root.remove();
  }
}

/* ---- 标题后面的绿色"译"徽标:条目下有译文 PDF 就显示(沉浸式翻译的译文也算) ---- */
function isTranslation(a) {
  // 前面必须有分隔符:individual.pdf、residual.pdf 这类原文不是译文
  return /[_\-.](?:dual|translation)\.pdf$/i.test(a.attachmentFilename || "") || a.hasTag("BabelDOC_translated");
}

/* 译文附件自己那一行也标"译":标题被截断时靠它和原件区分 */
function isTranslationFile(item) {
  return !!item?.isPDFAttachment?.() && isTranslation(item);
}

/* 译文附件的标记和条目上的绿色"译"区分开:灰色圆形,写目标语言(中、DE、NL……) */
function fileBadge(badge, item) {
  const code = /_([a-z]{2})(?:-[a-z]+)?_dual\.pdf$/i.exec(item.attachmentFilename || "")?.[1].toLowerCase();
  badge.textContent = !code ? "译" : code === "zh" ? "中" : code.toUpperCase();
  badge.style.background = "#8b919c";
  badge.style.borderRadius = "999px";
  if (badge.textContent.length > 1) {
    badge.style.width = "auto";
    badge.style.padding = "0 .45em";
  }
}

function hasTranslation(item) {
  if (!item?.isRegularItem?.()) return false;
  return item.getAttachments().some(id => {
    const a = Zotero.Items.get(id);
    return a && !a.deleted && a.isPDFAttachment() && isTranslation(a);
  });
}

async function addBadges(win) {
  for (let i = 0; i < 120 && alive && !win.closed; i++) {
    const view = win.ZoteroPane?.itemsView;
    if (view?._renderCell && view.tree) {
      if (Object.hasOwn(view, "_renderCell")) return;
      // 挂在这一个列表对象上,不改公共原型:其他插件先装后装都不受影响
      view._renderCell = function (index, data, column, ...rest) {
        const cell = Object.getPrototypeOf(this)._renderCell.call(this, index, data, column, ...rest);
        try {
          const item = column.primary && this.getRow(index)?.ref;
          const status = item && statuses.get(item.id);
          if (status) cell.appendChild(statusBadge(win.document, status));
          else if (item && ![...cell.querySelectorAll("span")].some(s => s.textContent.trim() === "译") && (hasTranslation(item) || isTranslationFile(item))) {
            const badge = win.document.createElement("span");
            badge.className = "bilingual-pdf-badge";
            badge.textContent = "译";
            badge.title = item.isRegularItem() ? "已有译文" : "这是译文";
            badge.style.cssText = "display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;" +
              "width:1.45em;height:1.45em;margin-inline-start:.45em;border-radius:3px;box-sizing:border-box;" +
              "font-size:.75em;line-height:1;font-weight:600;background:#0d9488;color:#fff;";
            if (!item.isRegularItem()) fileBadge(badge, item);
            cell.appendChild(badge);
          }
        }
        catch (e) { Zotero.logError(e); }
        return cell;
      };
      view.tree.invalidate();
      return;
    }
    await Zotero.Promise.delay(500);
  }
}

/* 翻译进度也显示在标题后面:排队 / 准备中 / 翻译中 37% / 翻译完成 / 翻译失败(鼠标放上去看原因) */
const STATUS_COLORS = { waiting: "#6b7280", running: "#2563eb", done: "#0d9488", failed: "#dc2626" };

function statusBadge(doc, { state, text, tip, percent }) {
  const badge = doc.createElement("span");
  badge.className = "bilingual-pdf-status";
  badge.textContent = text;
  badge.title = tip || text;
  const color = STATUS_COLORS[state];
  const background = state === "running"
    ? `linear-gradient(to right, ${color} ${percent || 0}%, #7da2f0 ${percent || 0}%)` : color;
  badge.style.cssText = "display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;" +
    "height:1.6em;padding:0 .5em;margin-inline-start:.45em;border-radius:3px;box-sizing:border-box;" +
    `font-size:.75em;line-height:1;font-weight:600;white-space:nowrap;background:${background};color:#fff;`;
  return badge;
}

function setStatus(pdf, status) {
  const id = pdf.parentItemID || pdf.id;
  if (status) statuses.set(id, status);
  else statuses.delete(id);
  for (const win of Zotero.getMainWindows()) win.ZoteroPane?.itemsView?.tree?.invalidate();
}

function removeBadges(win) {
  const view = win.ZoteroPane?.itemsView;
  if (!view || !Object.hasOwn(view, "_renderCell")) return;
  delete view._renderCell;
  view.tree?.invalidate();
}

/* ---- "期刊分区"列(中科院分区只对中文读者有意义,目标语言不是中文时改用 JCR 分区):会议显示缩写,期刊查本地的 journal_ranks.json,不联网 ---- */
const RANK_COLORS = { "SCI": ["#0d9488", "#fff"], "1区": ["#e64c4c", "#fff"], "2区": ["#f0932b", "#fff"],
  "3区": ["#f5c542", "#5c4300"], "4区": ["#b8bcc4", "#fff"], conference: ["#5b6ee1", "#fff"], IF: ["#6b7280", "#fff"] };
// 不同学科的影响因子不能直接比大小,所以按 JCR 学科内分区上色,和中科院 1–4 区同色
for (const n of [1, 2, 3, 4]) RANK_COLORS["Q" + n] = RANK_COLORS[n + "区"];
const IF_TEXT = /^\d+\.\d(?: (Q[1-4]))?$/;
let rankTable = null;
let rankColumns = [];

function plainName(name) {
  return (name || "").toLowerCase().replace(/&/g, " and ").replace(/[^a-z0-9]+/g, " ").trim();
}

async function loadRanks() {
  const conferences = await readJSON("conferences.json");
  // 没有这个文件时期刊留空
  const raw = await IOUtils.exists(rootPath("journal_ranks.json")) ? await readJSON("journal_ranks.json") : { journals: [] };
  return {
    useJCR: (await languageState()).code !== "zh-CN",
    edition: raw.edition,
    ifEdition: raw.if_edition,
    journals: new Map(raw.journals.map(j => [plainName(j.name), j])),
    conferences: conferences.map(c => ({ tag: c.tag, name: c.name,
      match: new RegExp(c.match), doi: c.doi && new RegExp("^10\\.\\d+/(?:" + c.doi + ")", "i") })),
  };
}

/* 不在 conferences.json 里的会议:只取原文写明的缩写,找不到就返回空,不用首字母去猜 */
const NOT_CONFERENCE = new Set(("IEEE ACM CVF RSJ IET IEE SPIE IFIP IFAC AIP IOP ASME AIAA USENIX SIAM IAPR EURASIP OSA " +
  "MTT SSCS CASS CAS EDS AP EMBS COMSOC CEDA PELS SIG USA UK UAE EU CMOS VLSI ULSI LSI RF IC ICS AI ML IOT MEMS EMC HPC GPU FPGA LNCS LNAI CCIS ISBN ISSN DOI").split(" "));

function acronym(text) {
  const word = text.trim().replace(/\s*['’]?(19|20)?\d\d$/, "").replace(/^(19|20)\d\d\s*/, "").trim();
  if (!/^[A-Z][A-Za-z0-9]*(-[A-Z][A-Za-z0-9]*)*$/.test(word) || word.length > 12) return "";
  if ((word.match(/[A-Z]/g) || []).length < 3 || /^[IVXLC]+$/.test(word)) return "";
  return NOT_CONFERENCE.has(word.split("-")[0].toUpperCase()) ? "" : word;
}

function conferenceAcronym(names, series, doi) {
  for (const name of names) {  // ... Conference on Something (ABCD 2024)
    for (const [, inner] of name.matchAll(/\(([^()]+)\)/g)) if (acronym(inner)) return acronym(inner);
  }
  for (const name of [...names, series]) {  // ABCD '24: ...
    const lead = /^([A-Za-z0-9-]+)\s*['’]\d\d\b/.exec(name);
    if (lead && acronym(lead[1])) return acronym(lead[1]);
  }
  // IEEE 会议的 DOI:10.1109/ABCD12345.2024.…
  const code = /^10\.(?:1109|23919)\/([A-Za-z-]+)/.exec(doi);
  if (code && acronym(code[1])) return acronym(code[1]);
  for (const name of names) {
    if (!/[a-z]/.test(name)) continue;  // 全大写的名称分不出哪个是缩写
    for (const word of name.split(/[\s/,:;.()–—]+/)) if (acronym(word)) return acronym(word);
  }
  return "";
}

function findRank(item) {
  if (!rankTable || !item?.isRegularItem?.()) return null;
  const rawNames = ["publicationTitle", "proceedingsTitle", "conferenceName"]
    .map(f => item.getField(f) || "").filter(Boolean);
  const names = rawNames.map(plainName);
  for (const name of names) {
    const journal = rankTable.journals.get(name);
    if (journal) return { journal };
  }
  const doi = (item.getField("DOI") || "").replace(/^https?:\/\/(dx\.)?doi\.org\//i, "").trim();
  const conference = rankTable.conferences.find(c => names.some(n => c.match.test(n)) || c.doi?.test(doi));
  if (conference) return { conference };
  if (Zotero.ItemTypes.getName(item.itemTypeID) !== "conferencePaper") return null;
  // 类型标成会议论文的期刊文章:不把期刊的缩写当成会议
  if (names.some(n => /\b(journal|transactions|letters|magazine)\b/.test(n))) return null;
  const tag = conferenceAcronym(rawNames, item.getField("series") || "", doi);
  return tag ? { conference: { tag } } : null;
}

function impactFactor(item) {
  const journal = findRank(item)?.journal;
  if (journal?.if == null) return "";
  return Number(journal.if).toFixed(1) + (journal.jcr ? " " + journal.jcr : "");
}

/* 单元格的值同时用来排序,所以分区写在前面 */
function rankText(item) {
  const { journal, conference } = findRank(item) || {};
  if (conference) return conference.tag;
  if (!journal) return "";
  const zone = rankTable.useJCR ? journal.jcr : journal.zone && journal.zone + "区";
  return [zone, journal.sci && "SCI"].filter(Boolean).join(" ");
}

function rankTip(text) {
  const quartile = /(?:^| )(Q[1-4])(?: |$)/.exec(text)?.[1];
  if (quartile || IF_TEXT.test(text)) {
    const place = { Q1: "前 25%", Q2: "25–50%", Q3: "50–75%", Q4: "后 25%" }[quartile];
    return [rankTable?.ifEdition, place && `JCR ${quartile}:影响因子排在同学科${place}`].filter(Boolean).join("\n");
  }
  const conference = rankTable?.conferences.find(c => c.tag === text);
  return conference ? conference.name : /区|SCI$/.test(text) ? (!rankTable?.useJCR && rankTable?.edition) || "" : text || "";
}

async function addRankColumn() {
  const table = await loadRanks();
  if (!alive || rankColumns.length) return;
  rankTable = table;
  registerRankColumn("journalRank", table.useJCR ? "JCR 分区" : "期刊分区", false, rankText);
  registerRankColumn("impactFactor", "影响因子", true, impactFactor);  // 默认隐藏,右键列标题可以打开
}

function registerRankColumn(dataKey, label, hidden, dataProvider) {
  const key = Zotero.ItemTreeManager.registerColumn({
    dataKey,
    label,
    pluginID: "bilingual-pdf@local.zotero",
    enabledTreeIDs: ["main"],
    hidden,
    width: "95",
    minWidth: 40,
    staticWidth: true,
    zoteroPersist: ["width", "hidden", "sortDirection"],
    dataProvider: item => dataProvider(item),
    renderCell(index, data, column, isFirstColumn, doc) {
      const cell = doc.createElement("span");
      cell.className = `cell ${column.className}`;
      cell.title = rankTip(data);
      const value = IF_TEXT.exec(data);
      for (const text of value ? [data] : (data || "").split(" ").reverse()) {
        if (!text) continue;
        const [background, color] = RANK_COLORS[value ? value[1] || "IF" : text] || RANK_COLORS.conference;
        const tag = doc.createElement("span");
        tag.className = "bilingual-pdf-rank";
        tag.textContent = text;
        tag.style.cssText = "display:inline-block;padding:0 .45em;margin-inline-end:.3em;border-radius:3px;white-space:nowrap;" +
          `font-size:.85em;line-height:1.5;font-weight:600;background:${background};color:${color};`;
        cell.appendChild(tag);
      }
      return cell;
    },
  });
  if (key) rankColumns.push(key);
}

function removeRankColumn() {
  for (const key of rankColumns) Zotero.ItemTreeManager.unregisterColumn(key);
  rankColumns = [];
  rankTable = null;
}

/* 选中 PDF 就用它;选中条目或译文就找条目下第一个不是译文的 PDF */
async function sourcePDF(item) {
  if (item.isPDFAttachment()) {
    if (!isTranslation(item)) return item;
    item = item.parentItem;  // 不把译文再翻译一遍
  }
  if (!item?.isRegularItem?.()) return null;
  const best = await item.getBestAttachments();
  return best.find(a => a.isPDFAttachment() && !isTranslation(a)) || null;
}

function notify(title) {
  const pw = new Zotero.ProgressWindow({ closeOnClick: true });
  pw.changeHeadline("左右对照翻译");
  const line = new pw.ItemProgress("attachmentPDF", title);
  pw.show();
  return { pw, line };
}

async function translateItems(items, win) {
  const sources = new Map();
  for (const item of items) {
    const pdf = await sourcePDF(item);
    if (pdf) sources.set(pdf.id, pdf);
  }
  if (!sources.size) {
    const { line, pw } = notify("选中的条目没有可翻译的 PDF");
    line.setError();
    pw.startCloseTimer(5000);
    return [];
  }
  const { code: lang, label } = await languageState();  // 排队后再改语言,不影响已经排队的
  const suffix = `_${lang}_dual.pdf`;
  const jobs = [];
  for (const pdf of sources.values()) {
    if (pending.has(pdf.id)) continue;
    const siblings = pdf.parentItem ? Zotero.Items.get(pdf.parentItem.getAttachments()) : [];
    const old = siblings.find(a => a.attachmentFilename?.endsWith(suffix));
    if (old && win && !Services.prompt.confirm(win, "左右对照翻译",
      `这篇已经有对照译文:\n${old.attachmentFilename}\n\n要再翻译一份吗?(旧的会保留)`)) continue;
    pending.add(pdf.id);
    const ui = notify("排队中:" + pdf.attachmentFilename);
    setStatus(pdf, { state: "waiting", text: "排队中" });
    const job = queue.then(() => translateOne(pdf, ui, lang, label)).finally(() => pending.delete(pdf.id));
    queue = job.catch(() => {});
    jobs.push(job);
  }
  return Promise.all(jobs);
}

async function translateOne(pdf, { pw, line }, lang, label) {
  let outdir;
  try {
    if (!alive) throw new Error("插件已停用");
    const path = await pdf.getFilePathAsync();
    if (!path) throw new Error("本地没有这个 PDF 文件,请先在 Zotero 里打开一次");
    const root = PathUtils.join(Services.dirsvc.get("Home", Ci.nsIFile).path, "ZoteroTranslate");
    outdir = await IOUtils.createUniqueDirectory(PathUtils.tempDir, "zotero-bilingual");
    line.setText("准备中:" + pdf.attachmentFilename);
    setStatus(pdf, { state: "running", text: "准备中", percent: 0 });

    const proc = await Subprocess.call({
      command: PathUtils.join(root, ".venv", "Scripts", "python.exe"),
      arguments: ["-u", PathUtils.join(root, "translate.py"), path, "-o", outdir, "--lang", lang],
      environment: { PYTHONUTF8: "1" },
      environmentAppend: true,
      workdir: root,
      stderr: "pipe",  // 不能用 "ignore":那样翻译程序一启动就会退出
    });
    current = proc;
    let errors = "";
    const errorsRead = (async () => {
      let text;
      while ((text = await proc.stderr.readString())) errors = (errors + text).slice(-2000);
    })().catch(() => {});
    let buffer = "", result = null, failure = null, chunk;
    while ((chunk = await proc.stdout.readString())) {
      buffer += chunk;
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const text of lines) {
        let event;
        try { event = JSON.parse(text); } catch (e) { continue; }
        if (event.type === "progress") {
          line.setProgress(Math.max(1, event.percent));
          line.setText(`${event.percent}%  ${pdf.attachmentFilename}`);
          setStatus(pdf, { state: "running", text: `翻译中 ${event.percent}%`, percent: event.percent });
        }
        else if (event.type === "done") result = event;
        else if (event.type === "error") failure = event.message;
      }
    }
    const { exitCode } = await proc.wait();
    if (!result && !failure && exitCode === 0) {  // 没收到完成消息,但译文已经生成
      const made = (await IOUtils.getChildren(outdir)).find(p => p.endsWith(`_${lang}_dual.pdf`));
      if (made) result = { path: made, seconds: "?" };
    }
    if (!result) {
      await errorsRead;
      const reason = errors.trim().split("\n").pop().trim();
      throw new Error(failure || (alive ? "翻译程序意外退出" : "插件已停用") + (reason ? ":" + reason : "") +
        ",详见 ZoteroTranslate\\last_run.log");
    }

    const options = { file: result.path };
    if (pdf.parentItemID) options.parentItemID = pdf.parentItemID;
    else {
      options.libraryID = pdf.libraryID;
      options.collections = pdf.getCollections();
    }
    const added = await Zotero.Attachments.importFromFile(options);
    // Zotero 按标题给附件排序:标题以原文的标题开头,译文就紧跟在原文后面
    const name = pdf.getField("title") || pdf.attachmentFilename;
    added.setField("title", `${name} - ${label}对照`);
    added.addTag("BabelDOC_translated");
    await added.saveTx();
    line.setProgress(100);
    line.setText(`完成(${result.seconds} 秒)` +
      (result.failed ? `,有 ${result.failed} 次请求失败,个别段落可能是英文` : ""));
    pw.startCloseTimer(8000);
    const finished = { state: "done", text: "翻译完成", tip: `用时 ${result.seconds} 秒` };
    setStatus(pdf, finished);
    Zotero.Promise.delay(60000).then(() => {  // 一分钟后换回"译"徽标
      if (statuses.get(pdf.parentItemID || pdf.id) === finished) setStatus(pdf, null);
    });
    return added;
  }
  catch (e) {
    Zotero.logError(e);
    line.setError();
    line.setText("失败:" + e.message);
    if (alive) setStatus(pdf, { state: "failed", text: "翻译失败", tip: e.message + "\n右键可以重新翻译" });
    throw e;
  }
  finally {
    current = null;
    // 临时文件夹删不掉(例如被杀毒软件占用)不影响结果
    if (outdir) await IOUtils.remove(outdir, { recursive: true, ignoreAbsent: true }).catch(e => Zotero.logError(e));
  }
}
