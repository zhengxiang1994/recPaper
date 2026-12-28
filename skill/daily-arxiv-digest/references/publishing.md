# 保存结果与发布

`<发布脚本>` 为 `scripts/publication.py`。从本仓库指定分支的同一 commit 恢复状态与输入。原生 Git 和 Connector 共用计划生成及回读校验。

## 固定命令

```text
python "<发布脚本>" --workspace "<工作区>" checkpoint --batch "<batch.json>"
python "<发布脚本>" --workspace "<工作区>" checkpoint --prepared "<prepared.json>"
python "<发布脚本>" --workspace "<工作区>" publish --prepared "<prepared.json>"
```

Git 默认发布到本仓库的 `origin/main`，可用 `--remote`、`--branch` 指定目标。`checkpoint` 保存公告、已准备输入、候选清单、判定和草稿，不推进筛选状态。`publish` 保留来源定位、哈希和复核记录。PDF、论文首页文本、逐页提取文本和含本机路径的中间文件只留在运行机本地。判定、草稿和筛选说明不写邮箱。上传前仍须用本地原文核对哈希。

首页使用 `## 论文解读` 索引区，发布脚本兼容并转换旧的 `## 日报与周报` 标题。入口只展示日期、论文主题和篇数，不附筛选记录链接；索引区外的介绍、复用说明和已列出的历史入口均保留。未列在首页的历史成刊不会被重新加入。

`runtime/` 是当前流程的持久存储，不能整体删除。`state.json` 累计保留已筛选、已交付、待核实、覆盖缺口和已完成运行标识。每次完成发布时，当前 Git 树保留最新日期下的全部已完成轮次及全部未完成任务；它们引用的来源、证据和仍有未处理候选的公告也会保留。inbox、独立 backfill 输入和迁移记录不自动删除。

清理与新结果、状态写入同一个提交。新结果未提交时不删旧运行；回读同时核对新增文件和旧文件确实已移除，再同步清理未改动的本地副本。无法从精确远端 commit 恢复保留任务的元数据时停止，不能猜测依赖后删除。已经归档的运行依赖 `state.json` 防重复，不从旧提交重新下载或重跑。历史回放如确有需要，在隔离目录恢复原提交和原 release。

滚动清理仅影响当前树保留的运行快照，Git 历史仍然存在。

`publish` 校验本轮结果，生成新状态，再用一次最终提交保存运行记录、筛选记录和状态。有日报时一并保存正文、摘要译文、原图和首页索引。零入选只保存运行结果，不创建 `digests/<日期>/`，不更新首页。筛选记录始终保存在运行目录的 `SCREENING.md`。

最终提交经精确远端 tree 回读确认后才报告 `state_saved=true` 并通知用户。图像保持二进制原字节。提交失败不表示已交付；提交成功但回读中断时，恢复同一运行并重复 `publish`，识别已保存的结果，无需再次解读或另发一期日报。

状态在 prepare 后发生冲突时停止并协调，不能覆盖其他运行；已 checkpoint 的 prepared 输入字节不可改写。受控同日补筛使用独立轮次，发布端再次检查原空跑记录及当天是否已有日报，不以新轮次覆盖旧稿。早期中断由 prepared checkpoint 接续，缺失的本地原文缓存按需重建。旧 release 的未完成运行用原 release 恢复；历史已完成记录无需迁移。

## 可选的本地导出

日更和发布无需导出。如需一份不含运行状态的轻量副本，可在仓库根目录执行 `python skill/daily-arxiv-digest/scripts/export_public.py <仓库外的新目录>`。它只读取本地 HEAD，在副本中以原文链接替代图片并省略摘要译文，不改本仓库的成刊。

## 仅有 GitHub Connector 时

读取当前分支 commit，从该精确 commit 取得完整递归 tree、`runtime/state.json` 和首页 `README.md`。tree 文件追加 `commit_sha`，保留原响应字段：

```text
python "<发布脚本>" --workspace "<工作区>" plan --phase checkpoint --batch "<batch.json>" --base-commit "<SHA>" --remote-tree "<tree.json>" --output "<plan.json>"
python "<发布脚本>" --workspace "<工作区>" plan --phase complete --prepared "<prepared.json>" --base-commit "<SHA>" --remote-tree "<tree.json>" --remote-state "<state.json>" --remote-readme "<远端README.md>" --output "<plan.json>"
```

prepared checkpoint 同样提供 `--prepared` 与精确 `--remote-state`。有日报时从完整远端 README 生成索引，保留已列出的解读和说明。`complete` 计划已包含最终状态，不再分 artifacts/state 两次提交。

用同一 release 的 [Connector 执行函数](connector-publish.js) 在 code mode 传输 `plan.files` 和 `plan.deletions`：分块读取 base64，逐 blob 比对 SHA；删除项使用 `sha: null` 与新文件一起创建 tree/commit，以 `expected_sha` 约束分支更新，再从该 commit 读取 tree 并执行 `verify`。不能忽略删除项，也不能单独先删文件。Windows PowerShell 配置 `shell: "powershell"`；Bash 使用默认值。不要打印或手工复制整段 base64。分支冲突时读新 HEAD 并重新生成计划，不强推。

## 通知

以发布回读的本轮记录为准。用 `coverage_status` 看当日来源，用 `delivery_status` 看是否出刊。累计待核实 `pending_total` 含人工复核 `manual_pending`，两者之差是累计自动重试量。`pending_retries` 只统计本轮。筛选页按同一套规则展示本轮与累计待核实量。历史挂起可能让总状态保持 `partial`，不要据此判定本轮执行失败。

仅发布结果 `new_delivery=true` 时发送阅读概览和日报链接；`already_complete=true` 表示恢复已完成运行，不重复交付。正常零入选默认静默，任务必须回复时仅一句。来源获取失败、覆盖不足和需要处理的未决问题按实际范围说明，不报“今日无论文”。已知历史缺口继续保存在记录中，有变化或需要处理时再提示；相同挂起原因不每日重复通知。

