# 运行与状态

下文 `<脚本>` 指本 skill 的 `scripts/arxiv_digest.py`，`<发布脚本>` 指 `scripts/publication.py`，`<工作区>` 为恢复的仓库根目录。所有命令使用同一个 Python 解释器；运行目录为 `runtime/runs/YYYYMMDD/`，受控同日补筛使用 `YYYYMMDD-rNN/`，日报仍为 `digests/YYYY-MM-DD/README.md`。

## 版本加载

默认跟随任务指定仓库与分支，任务说明不必手写版本号、fingerprint 或 commit。启动时先解析分支 HEAD 为一个精确 commit；从这个 commit 恢复完整 `skill/daily-arxiv-digest/`（包括 `release.json`），执行 `release` 校验，之后读取并遵循这份 `SKILL.md` 及引用文档。不得从移动中的分支分别拼接文件，也不能只信任预装副本的自检：复用本地副本时，其版本和 fingerprint 还须与本次精确 commit 的清单一致。

本轮源码固定使用该快照，checkpoint 或发布时刷新远端提交不改变本轮代码版本。未完成任务按其 `prepared.json` 记录的 release 与 fingerprint 恢复原始源码后接续；不能直接改写为当前版本。源码、清单或状态恢复失败时停止并报告，不重写清单、不重置状态。若任务明确要求固定版本，则遵循该约束，并用 `--expect-version`、`--expect-fingerprint` 校验。

## 抓取与接续

本仓库的日更从已有 `runtime/state.json` 接续。自行运行时请另建仓库和独立工作区，首次建立自己的历史才执行一次 `init-state --new-history` 并保存初始状态。

从任务指定的精确远端 commit 恢复 `runtime/state.json`、已有批次、补查结果、inbox 和未完成运行，不能用对话记忆或另一个临时目录代替。状态缺失或损坏时报告；仅明确建立新历史才用 `init-state --new-history`。只剩已发布索引时，`init-state --published-index` 可恢复已交付去重，不能恢复历史排除和覆盖。

```text
python "<脚本>" release
python "<脚本>" --workspace "<工作区>" capture
python "<发布脚本>" --workspace "<工作区>" checkpoint --batch "<batch.json>"
python "<脚本>" --workspace "<工作区>" status
```

`capture` 只取得官方 cs.IR RSS，将原始响应及解析结果存入 `runtime/batches/<公告日期>/`，不读取日报状态、不调用历史 API，也不要求 PDF、图片或公式依赖。即使旧日报尚未完成，也先保存当前公告，避免源刷新后丢失。原生 Git 不可用时按发布说明使用 Connector 完成同一 checkpoint。

`status` 在保存公告后离线检查。看 `unfinished_runs` 接续旧 checkpoint，`previous_workday_missing` 给出按北京时间回溯到上一个周一至周五、但未找到完成记录的日期。`source_warning` 提示 RSS 缺批次或空源，按 UTC 公告日核对节假日及上游停发通知。检查不改状态、不补跑，保留既有缺口。

换机接续未完成轮次时，先用 `check --stage review` 核对 `pdf_text_backend`，尽量与原机器保持一致。Poppler 和 PyMuPDF 提取同一份 PDF，也可能得到不同的文本字节。按以下顺序接续。

1. 按已保存的 `shortlist.json` 重跑 `screen`，恢复本地首页和全文。
2. 对照 `selected.json` 核对来源位置及哈希。若字节有变化，重新核实原文和判定，再用新提取结果同步更新对应 `source`、`company_source` 和 `online_ab_source` 的 `sha256`。
3. 执行 `screening-audit`。有入选项时继续准备材料和视觉复核。

已完成轮次重复执行 `publish` 只校验已提交结果，以 `already_complete=true` 结束，无需重新筛选。没有未完成运行且当天尚未准备时才准备新一轮。

```text
python "<脚本>" --workspace "<工作区>" prepare
python "<发布脚本>" --workspace "<工作区>" checkpoint --prepared "<prepared.json>"
```

同日 RSS 内容变化时另存不可变快照（日期加解析内容哈希）；相同内容复用原快照。已完成当日运行但尚未出刊时，执行 `prepare --retry-new`（兼容旧参数 `--retry-empty`）：仅从未使用的新快照补筛去重后的新增论文，不重复处理当日候选、pending 或仅由 inbox 提供的条目。覆盖标记或旧 pending 不阻止新论文进入筛选。没有新增候选则不创建轮次。命令新建 `YYYYMMDD-r01` 等轮次，原 prepared、manifest 和累计完成记录保持不变。已有未完成轮次先接续；已出刊则只保存新快照，留给下一日，不覆盖、不重发。历史覆盖缺口不会自动清除。

`prepare` 完全离线，合并已保存公告的 new/cross、成功历史补查、可自动重试的 pending 和显式 intake，按完整版本 ID 去重。replace/replace-cross 仅回收论文 ID 在 screened、pending、digested 中均未出现的项；同论文优先已有正常候选、pending 或显式 intake，否则仅保留最高数值版本。已处理论文的修订不自动重审；不能用首次提交时间截掉新 cross-list。同日已有 prepared 时直接恢复，不另抓一份候选。挂起项留在状态中，需要明确重审时用 `enqueue`。state schema 3 原样沿用；旧 release 的未完成运行使用其原 release 完成，历史已完成记录无需迁移。

## 筛选与解读

依赖见 `scripts/requirements.txt`。需要诊断时用 `check --stage capture|review|publish`，按当前阶段安装依赖。PDF 文本优先系统 `pdftotext`，否则 PyMuPDF；不引入布局服务。公式使用 Node 和锁定 KaTeX：按 `scripts/package-lock.json` 安装，设置 `DIGEST_NODE_MODULES` 或使用 `CODEX_PRIMARY_RUNTIME_NODE_MODULES`。

```text
python "<脚本>" screen --prepared "<prepared.json>" --shortlist "<shortlist.json>"
python "<脚本>" screening-audit --prepared "<prepared.json>" --selected "<selected.json>"
python "<发布脚本>" --workspace "<工作区>" checkpoint --prepared "<prepared.json>"
python "<脚本>" materialize --prepared "<prepared.json>" --shortlist "<selected.json>"
python "<脚本>" assemble --prepared "<prepared.json>" --selected "<selected.json>"
```

`shortlist.json` 为 `{"paper_ids":["完整版本ID"]}`。`screen` 下载精确版本 PDF，提取首页、按页全文和候选 A/B 片段。片段无匹配不等于没有 A/B，判断依据及 selected 格式见选题规则。`screening-audit` 列出全部摘要排除项，重新阅读并修正原决定。零入选时跳过 `materialize`，仍执行 `assemble` 保存运行目录的筛选记录；它不会生成日报。随后调用发布命令保存本轮结果。

`materialize` 仅处理入选项，优先官方 HTML，失败记录在 `html_attempt` 并回退缓存 PDF；与筛选共用提取结果。PDF 身份优先取首页边缘自身完整版本标识；参考文献中的 ID 不能替代。arXiv 只给 TeX 编译的论文加印记，作者直传的 PDF 没有印记：此时仅当字节来自精确版本下载地址、且首页复现记录的标题、前两页覆盖原始摘要时接受，`checks.identity_method` 记为 `exact_url_title_abstract`。印记指向其他版本、标题或摘要对不上时不能批准，保留 manual pending。

```text
python "<脚本>" render-pages --manifest "<manifest.json>" --pages "1,4,7"
python "<脚本>" extract-figure --manifest "<manifest.json>" --page 4 --clip "90,80,522,452" --output "<日报目录>/assets/<论文ID>-architecture.png" --caption "实际图名"
python "<脚本>" approve-visual-review --manifest "<manifest.json>" --checked-pages "1,4,7" --note "实际查看后的核对结论"
```

页码从 1 开始，clip 为 PDF 左、上、右、下坐标。查看首页及实际引用的公式、表格、裁图页，确认身份和提取质量后批准。HTML 与 PDF 路径均需视觉核对，缓存和审阅绑定当前来源哈希。

已完成轮次如需离线预览，在隔离检出中执行 `restore-review-evidence --prepared <prepared.json> --selected <selected.json>`，再运行 `finish --preview` 或 `assemble`。须保留完成记录、发布清单、判定输入、审阅记录和原图。核对通过后无需恢复本地提取文本。首次发布仍需原文字节校验。

完整发布通过远端回读后，工具会清理已归档旧轮次的本地 PDF、提取文本、审阅缓存及渲染页。最新日期的各轮、未完成轮次、仍跟踪的文件及自写笔记保留。需要长期留存的原文请另存到运行目录以外。

## 来源覆盖与补查

RSS 以 channel/item 的 `pubDate` 接续，统一 UTC；`lastBuildDate` 只表示生成时间。只有保存了请求日期之前全部应有公告日，才能认证 covered；跳过日以 feed 声明为准。带新 `pubDate` 却没有任何 item 的快照表示 feed 尚未填充，不认证该公告日：本轮记为 limited 并登记缺口，`last_rss_batch` 不前移；同日取得非空快照后用 `prepare --retry-new` 补筛。首次覆盖窗口默认 72 小时，之后从 `last_discovery_at` 回退 6 小时。

状态分别记录发现进度、连续完整覆盖进度、最近完整 RSS 公告批次和历史缺口。本轮完整覆盖可以成功，历史缺口保留，不能随新日报成功而消失。可自动重试的 pending 连同候选元数据进入下一轮，挂起项等待明确重审。

历史 API 补查是独立维护任务，不在每日关键路径：

```text
python "<脚本>" --workspace "<工作区>" backfill --start "<ISO时间>" --end "<ISO时间>"
python "<发布脚本>" --workspace "<工作区>" checkpoint --paths "<history.json>" "<api-000.xml>"
python "<脚本>" --workspace "<工作区>" enqueue --paper "<完整候选元数据.json>" --reason "<回收或重审原因>"
python "<发布脚本>" --workspace "<工作区>" checkpoint --inbox "<inbox条目.json>"
```

保存 backfill 返回目录内的 history 和全部原始 API 页。只有完整完成的补查进入 prepare；API 的首次提交时间不认证公告完整性。`enqueue` 将试跑发现或误排条目送入下一轮正式筛选，已交付版本不会重复；原历史判断不直接改写。

`repair-coverage --gap-id <id> --snapshots <rss.xml...>` 只接受保存的完整官方 RSS 批次，逐日核对缺口并将新版本加入 pending。修复状态与 `runtime/coverage-repairs/` 一同持久保存。没有历史快照就保留缺口，API 或手工 ID 列表不能替代。

## 回放与维护

```text
python "<脚本>" --workspace "<隔离工作区>" init-state --new-history
python "<脚本>" --workspace "<隔离工作区>" replay --snapshot "<保存的prepared.json>" --run-date YYYYMMDD
python "<脚本>" --workspace "<隔离工作区>" finish --prepared "<回放prepared.json>" --selected "<selected.json>" --digest "<日报路径>" --preview
```

`finish` 仅用于 preview，不推进正式状态；零入选时省略 `--digest`。回放使用保存的原始候选及同版本原文，不使用当前 feed 冒充历史。它验证快照内的筛选和解读，不能证明快照外召回。

发布源码统一使用 LF 换行，Git 检出由仓库的 `.gitattributes` 保证。通过 Connector 恢复源码时按 blob 原始字节写入，保留文件末尾换行；不要用会去除空白的字符串处理重建文件。

源码修改后，维护者生成新版本的 `release.json`，运行 `release` 和 `python -m unittest discover -s <Skill目录>/tests -v`，并从全新检出再次校验。日常任务只校验清单，不能重写以绕过版本不符。跟随分支的任务在更新合入后自动加载新版本，无需修改任务说明；只有明确固定版本的任务需要同步更新其版本约束。升级不重置 `runtime/state.json`，旧版未完成运行仍按原版接续。

