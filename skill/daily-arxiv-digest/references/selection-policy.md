# 选题与证据

## 按任务宽召回

筛选本批次带 `cs.IR` 分类（含 cross-list）的未处理版本及待核实版本，范围是搜索、推荐、广告及直接服务于这些任务的大模型方法：查询理解、召回与索引、相关性与排序、用户/物品建模、CTR/CVR、出价与投放优化等。

标题摘要阶段按论文实际解决的任务判断。长期记忆、临床问答、RAG 或 Agent 等应用名称不决定是否相关；只要方法直接研究上述任务，就进入正文核验。摘要未提到公司或 A/B 不能作为排除理由。

只有任务明确不相关才作摘要级 `off_topic` 排除，理由写清“论文解决什么任务，为什么不属于选题范围”。完成初筛后，重新阅读 `screening-audit` 给出的全部摘要排除项，按同一标准复核并更新原决定，不另设批准文件。

## 从当前原文核验两项硬门槛

| 门槛 | 通过依据 | 证据来源 |
|---|---|---|
| 大型科技平台作者 | 至少一位作者隶属于具有大规模线上产品或基础设施的成熟互联网、电商、内容、广告或科技平台；公司研究院计入 | 当前版本 PDF 首页作者机构 |
| 生产线上 A/B | 生产流量上的 control/treatment 或 A/B/online experiment，并报告线上业务指标变化 | 当前版本正文实验部分 |

公司范围包括 Google、Meta、Microsoft、Amazon、ByteDance、Alibaba、Tencent、Kuaishou、Meituan、Baidu、Netflix、Spotify、Huawei、Xiaohongshu；同等级未列公司记录规模依据。大学、初创公司、传统金融企业等不满足此门槛。作者机构与实验平台分别核验：使用某平台的数据、业务或产品不能证明作者受雇于该平台。

离线指标、公开工业数据集、simulation、online inference 不属于生产 A/B。线上证据说明实际部署改动、baseline 和业务指标；周期、流量/随机单位、显著性、资源变化未披露时记“未报告”，据此限制结论强度，不自动否定已核实的 A/B。

每项判定为 `yes`（核实）、`no`（充分检查后不符合）或 `unclear`（材料不足）。两项均为 `yes` 才入选；一项已确定为 `no` 即可停止，另一项注明未检查。无法取得充分材料的版本保留 `pending`，按待核实原因决定后续动作。

## 记录决定

机构证据用机构名称和原文页码，不抄邮箱、电话或通讯地址。原文路径和哈希用于本地核对，不将全文或首页写入判定和草稿。

`selected.json` 的 `decisions` 以完整版本 ID 为键覆盖全部候选，每项记录 `status`（selected/excluded/pending）、`stage`（abstract/fulltext）及具体 `reason`。`paper_ids` 与 selected 决定完全对应；入选必须经过 fulltext 核验。

- 摘要排除：`gate: "off_topic"`，按上述任务依据记录理由。
- 正文排除：`gate: "company"` 或 `"online_ab"`，记录 `read_status` 和 `source: {path, locator, sha256}`。材料充分时为 `available`；只有首页可读时，可用 `partial` 判断机构，不能据此判断实验没有 A/B。
- 待核实：记录 `retry: "automatic"`（临时超时、下载失败）或 `retry: "manual"`（材料身份不清、版本冲突、需要视觉核验），保留候选元数据、已有证据和缺失材料原因。同一版本连续 4 次自动重试仍失败（例如精确版本 PDF 持续 404）时，发布状态自动转为 manual，不再每日重试。manual 项保留在状态中，不随日常 prepare 重跑；获得新材料或明确重审时用 `enqueue` 唤醒。已有充分排除证据时按该来源排除。

入选的 `evidence` 保留可读说明，并分别关联机构和实验原文。3.2.0 起的新运行必须提供 `company_source` 和 `online_ab_source`；`path` 相对运行目录，`locator` 指向页码、章节或表号，`sha256` 使用 screen 输出的对应来源哈希。历史已发布记录无需补写。

```json
{
  "paper_ids": ["2608.00001v1"],
  "decisions": {
    "2608.00001v1": {
      "status": "selected", "stage": "fulltext",
      "reason": "已核实作者机构及生产线上 A/B"
    }
  },
  "evidence": {
    "2608.00001v1": {
      "large_tech_company": "yes", "company": "Example Technology",
      "company_evidence": "首页作者机构明确标注 Example Technology",
      "company_source": {"path": "papers/2608.00001v1/first-page.txt", "locator": "第 1 页作者机构", "sha256": "实际文件哈希"},
      "online_ab": "yes",
      "online_ab_evidence": "正文报告生产流量实验：新增召回通道，相对原生产系统的业务指标变化",
      "online_ab_source": {"path": "papers/2608.00001v1/screening.txt", "locator": "第 5 节、表 4", "sha256": "实际文件哈希"}
    }
  }
}
```

