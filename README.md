# Zotero 论文左右对照翻译

在 Zotero 里右键论文,生成**左英文、右译文**的对照 PDF(默认中文,也可以选德文等),自动挂回原条目。

- 排版用 [BabelDOC](https://github.com/funstory-ai/BabelDOC),保留图、表、公式和版面
- 翻译用你自己的账号:ChatGPT、Claude、Google Antigravity 的官方命令行,或任何 OpenAI 兼容接口(DeepSeek、Kimi、Ollama 等)
- 行内公式整体处理,上划线、分数线不会散架;参考文献逐条翻译、逐条对齐
- 条目标题后显示翻译进度和“译”标记;“期刊分区”列显示期刊的 SCI、中科院分区(非中文时为 JCR 分区)和会议缩写(ISSCC、VLSI、CVPR……)

目前只支持 **Windows + Zotero 8 或更新版本**。论文内容会发送给你选的模型服务商。

## 安装

1. 安装 [Git](https://git-scm.com/) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。
2. 打开 PowerShell,逐行运行(依赖较多,约 900 MB)。**文件夹必须在 `C:\Users\<你>\ZoteroTranslate`**,插件按这个位置找程序:
   ```powershell
   git clone https://github.com/elinahhh234/zotero-bilingual-pdf.git "$HOME\ZoteroTranslate"
   cd "$HOME\ZoteroTranslate"
   Copy-Item config.example.json config.json
   uv venv --python 3.13
   uv pip install -r requirements.txt
   ```
   不用 Git 也可以:点 Code → Download ZIP,解压后把文件夹改名为 `ZoteroTranslate`,放到上面的位置,再从 `cd` 那行开始。
3. 选一种翻译模型并登录(命令行工具需要先装 [Node.js](https://nodejs.org/)):

   | 用什么 | 准备 | `config.json` 的 `engine` |
   |---|---|---|
   | Claude 订阅 | `npm i -g @anthropic-ai/claude-code`,再 `claude.cmd auth login` | `claude`(默认) |
   | ChatGPT 账号 | `npm i -g @openai/codex`,再 `codex.cmd login` | `codex` |
   | Google Antigravity | 安装 `agy` 命令行,再 `agy login` | `agy` |
   | API key | 填 `openai_base_url`、`openai_api_key`、`openai_model` | `openai` |

4. Zotero → 工具 → 插件 → 右上角齿轮 → Install Plugin From File… → 选文件夹里的 `bilingual-pdf.xpi`。

## 使用

右键一篇或多篇论文 → **翻译成左右对照 PDF**。多篇会排队,翻译时不要关闭 Zotero。选中译文再点翻译,会改用同一条目下的原文。失败时标题后显示红色“翻译失败”,鼠标放上去看原因。

右键 → **对照翻译设置**,可以换目标语言、模型和 effort,下一篇生效。

目标语言有中文、德文、法文、西班牙文、意大利文、荷兰文,清单在 `languages.json`。中文、德文、荷兰文用一页测试文档实际翻译过,其他还没有。原文目前只支持英文。

模型清单在 `models.json`,可以自己增减;你的账号不一定能用里面的每个模型。

不用 Zotero 也能翻译:`.venv\Scripts\python.exe translate.py "论文.pdf"`,可以加 `--lang de` 指定语言

## 按你的领域调整

- **研究领域**:在 `config.json` 填 `"field": "analog and RF integrated circuit design"` 这样的英文描述,翻译用词会更准。留空就按一般学术论文翻译。
- **术语表(可选)**:新建 `glossary.csv`,第一行是 `source,target`,之后每行一个 `英文,中文`。电路方向可以直接用现成的:`Copy-Item glossary.circuits.example.csv glossary.csv`。这个文件只用于中文;其他语言用 `glossary.<代码>.csv`,如 `glossary.de.csv`

## 会议缩写和期刊分区

会议默认显示缩写,各领域通用。依次从这些地方找:

1. `conferences.json` 里的已知会议(电路、计算机视觉、机器学习、机器人等)
2. 会议名括号里的缩写,如 `… (SIGMOD)`
3. IEEE 会议的 DOI
4. 会议名里的大写缩写,如 `Computer Vision – ECCV 2020`

都找不到就留空,不会用首字母去猜。想补充会议或改显示的文字,编辑 `conferences.json`:`tag` 是显示的文字,`match` 是匹配会议名的正则(小写,标点换成空格),`doi` 可省略。重启 Zotero 生效。

期刊有两列:

- **分区**:目标语言是中文时显示 SCI 和中科院大类分区(2025年3月升级版);选其他语言时改为 SCI 和 JCR 分区(Q1–Q4),列名是“JCR 分区”
- **影响因子**(2025年,JCR 2026年6月发布):默认隐藏,右键列标题勾选后显示,可以按大小排序

数据在 `journal_ranks.json`,目前收录 354 种电子电气类期刊。影响因子的颜色按 JCR 学科内分区(Q1 红、Q2 橙、Q3 黄、Q4 灰,每 25% 一档),显示为 `5.6 Q1`。不同学科的影响因子不能直接比大小,看 Q 更公平。不在表里的期刊留空;其他领域可以按同样的格式自己加,重启 Zotero 生效。分区和影响因子仅供参考,以官方发布为准。

## 出错时

- 看 `last_run.log`。它含有你的本地路径和论文文件名,公开贴出来之前先删掉
- 登录失效:重新运行上表里的登录命令
- 额度用完:等恢复或换模型。已翻好的段落有缓存
- 公式显示异常:`config.json` 加 `"fuse_math": false`
- 参考文献异常:`config.json` 加 `"split_refs": false`

`config.json` 可能含 API key,已经在 `.gitignore` 里,不要发给别人。

## 改代码以后
测试不联网、不花额度,翻译请求发给本机的假模型:
```powershell
node tests\test_plugin.js
.venv\Scripts\python.exe tests\test_translate.py
```
改过 `plugin\`:先改 `plugin\manifest.json` 里的版本号,再运行 `python build_xpi.py` 重新打包,然后在 Zotero 里重新安装。
只改 `translate.py`、`refs.py`、`mathfuse.py` 不用重装,下一篇生效。

## 许可证

[AGPL-3.0](LICENSE)。依赖的 BabelDOC、pdf2zh-next 和 PyMuPDF 也使用 AGPL-3.0。译文仅供个人学习,请遵守论文版权和各模型服务的条款。
