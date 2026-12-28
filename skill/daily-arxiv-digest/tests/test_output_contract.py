import importlib.util
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from PIL import Image


SCRIPT = Path(__file__).parents[1] / "scripts" / "arxiv_digest.py"
SPEC = importlib.util.spec_from_file_location("arxiv_digest", SCRIPT)
digest = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = digest
SPEC.loader.exec_module(digest)


PAPER = {
    "versioned_id": "2609.12345v1",
    "title": "A Production Recommender",
    "authors": ["Alice Zhang", "Bo Li"],
    "abs_url": "https://arxiv.org/abs/2609.12345v1",
}
METADATA = {
    "affiliations": ["Example Technology"],
    "direction": "推荐召回｜多兴趣向量检索",
    "keywords": ["多兴趣召回", "集合预测", "动态检索"],
    "abstract_translation": "本文研究大规模推荐系统中的多兴趣召回，并报告离线实验与生产线上对照实验。",
    "reading_guide": {"priority": 1, "problem": "召回覆盖不足", "increment": "集合预测与动态检索",
                      "production_change": "替换多兴趣召回，点击率相对提升1.2%"},
}


def review(method_body: str = "方法以用户序列为输入，并输出用于检索的兴趣向量。") -> str:
    bodies = {
        "问题与洞察｜兴趣存在与表示联合学习": "固定数量的兴趣向量会浪费查询预算，也可能遗漏动态偏好。",
        "关键方法": method_body,
        "实验结论": "主结果、消融和效率实验分别支持准确率与查询成本主张。",
        "线上收益｜替换多兴趣召回，点击率 +1.2%": "落地场景：生产推荐流量。\n\n对比基线：现网多兴趣召回模型。\n\n线上实验收益：点击率提升 1.2%。",
    }
    return "作者用集合预测减少兴趣表示坍缩。\n\n" + "\n\n".join(f"## {name}\n\n{bodies[name]}" for name in bodies)


class PaperMetadataTests(unittest.TestCase):
    def test_card_uses_source_identity_and_translated_abstract(self):
        self.assertEqual([], digest.validate_paper_metadata(METADATA))
        card = digest.render_paper_card(PAPER, METADATA)
        self.assertIn(PAPER["title"], card)
        self.assertIn(PAPER["abs_url"], card)
        self.assertIn(METADATA["abstract_translation"], card)

    def test_short_title_keeps_original_paper_identity(self):
        metadata = {**METADATA, "short_title": "多兴趣召回：减少兴趣表示坍缩"}
        self.assertEqual([], digest.validate_paper_metadata(metadata))
        card = digest.render_paper_card(PAPER, metadata)
        self.assertTrue(card.startswith("## 多兴趣召回：减少兴趣表示坍缩\n\n### 📄 论文信息\n"))
        self.assertIn(f"[{PAPER['title']}]({PAPER['abs_url']})", card)
        self.assertIn(PAPER["title"], digest.render_overview_row(PAPER, metadata))
        self.assertTrue(digest.render_paper_card(PAPER, METADATA).startswith(f"## {PAPER['title']}\n"))

    def test_short_title_rejects_empty_multiline_or_oversized_values(self):
        for title in ("", "  ", None, 123, "标题\n第二行", "标题\u2028第二行", "文" * 81):
            with self.subTest(title=title):
                errors = digest.validate_paper_metadata({**METADATA, "short_title": title})
                self.assertTrue(any("short_title" in error for error in errors))

    def test_issue_heading_shows_two_topics_without_dropping_other_reviews(self):
        from edition import format_digest
        reviews = [f"## 主题{i}\n\n正文{i}" for i in (1, 2, 3)]
        text = format_digest({}, "20261023", [], reviews)
        self.assertEqual("# 搜广推论文速递｜2026-10-23｜主题1 · 主题2 等", text.splitlines()[0])
        self.assertIn("## 主题3\n\n正文3", text)
        self.assertIn("大厂线上 A/B 论文：3", text)

    def test_overview_is_for_readers_not_bookkeeping(self):
        from edition import format_digest
        prepared = {"window": {"start": "2026-11-03T05:49:53.787444+00:00", "end": "2026-11-04T10:56:59.719363+00:00"},
                    "coverage": {"status": "covered", "announcement_date": "2026-11-04"},
                    "open_coverage_gaps": [{"id": "g"}], "deferred_pending": ["2610.00001v1"]}
        text = format_digest(prepared, "20261104", [], ["## 主题\n\n正文"], {})
        self.assertIn("- 抓取窗口：2026-11-03 13:49 至 2026-11-04 18:56（北京时间）", text)
        self.assertIn("[SCREENING.md](SCREENING.md)", text)
        for noise in ("历史尚有", "待核实", "787444", "## 详细解读"):
            self.assertNotIn(noise, text)

    def test_papers_are_ordered_by_reading_priority_then_screening_order(self):
        from edition import priority_order
        self.assertEqual([2, 0, 3, 1], priority_order([2, 3, 1, 2]))
        self.assertEqual([0, 1], priority_order([1, 1]))

    def test_review_headings_nest_under_the_paper_heading(self):
        from edition import render_review, shift_headings
        body = "## 导读\n\n#### 细节\n\n```math\n# not a heading\n```\n\n```python\n## comment\n```\n\n## 实验"
        self.assertEqual("### 导读\n\n##### 细节\n\n```math\n# not a heading\n```\n\n```python\n## comment\n```\n\n### 实验",
                         shift_headings(body))
        self.assertEqual("### 问题\n\n#### 细节", shift_headings("#### 问题\n\n##### 细节"))
        self.assertEqual("正文，没有小节。", shift_headings("正文，没有小节。"))
        rendered = render_review(PAPER, METADATA, "#### 问题\n\n正文")
        self.assertIn("### 📄 论文信息", rendered)
        self.assertTrue(rendered.endswith("### 问题\n\n正文"))

    def test_overview_row_contains_link_and_compact_metadata(self):
        row = digest.render_overview_row(PAPER, METADATA)
        self.assertIn(f"[{PAPER['title']}]({PAPER['abs_url']})", row)
        self.assertIn(METADATA["reading_guide"]["problem"], row)
        self.assertIn(METADATA["reading_guide"]["increment"], row)
        self.assertIn(METADATA["reading_guide"]["production_change"], row)

    def test_overview_row_escapes_markdown_table_delimiters(self):
        paper = {**PAPER, "title": "Ranking | Retrieval"}
        metadata = {**METADATA, "reading_guide": {**METADATA["reading_guide"], "problem": "召回 | 排序"}}
        row = digest.render_overview_row(paper, metadata)
        self.assertIn(r"Ranking \| Retrieval", row)
        self.assertIn(r"召回 \| 排序", row)

    def test_metadata_rejects_summary_side_channels(self):
        value = {**METADATA, "summary": "解读者总结"}
        self.assertIn(
            "paper metadata has unsupported fields: summary",
            digest.validate_paper_metadata(value),
        )

    def test_short_company_name_is_valid_selection_evidence(self):
        prepared = {"candidates": [{**PAPER, "arxiv_id": "2609.12345"}]}
        payload = {
            "paper_ids": [PAPER["versioned_id"]],
            "evidence": {
                PAPER["versioned_id"]: {
                    "large_tech_company": "yes",
                    "company": "美团",
                    "company_evidence": "PDF 首页标注美团",
                    "online_ab": "yes",
                    "online_ab_evidence": "正文报告生产流量对照实验",
                }
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            selected_path = Path(directory) / "selected.json"
            paper_dir = Path(directory) / "papers" / PAPER["versioned_id"]
            paper_dir.mkdir(parents=True)
            for field, filename, locator in (("company_source", "first-page.txt", "第1页作者机构"),
                                             ("online_ab_source", "screening.txt", "第5节线上实验")):
                source = paper_dir / filename
                source.write_text(locator)
                payload["evidence"][PAPER["versioned_id"]][field] = {
                    "path": source.relative_to(Path(directory)).as_posix(), "locator": locator,
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
            selected_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            selected = digest.read_selected(prepared, selected_path, require_evidence=True)
        self.assertEqual([PAPER["versioned_id"]], [paper["versioned_id"] for paper in selected])


class MarkdownMathTests(unittest.TestCase):
    def test_supported_math_passes(self):
        text = "变量 $x$ 表示兴趣。\n\n```math\nL = L_{main} + \\lambda L_{aux}\n```\n\n其中 $L$ 是训练目标。"
        self.assertEqual([], digest.lint_markdown_math(text))

    def test_escaped_delimiters_and_unbalanced_math_fail(self):
        errors = digest.lint_markdown_math(r"错误的 \(x\) 与 $y")
        self.assertTrue(any("escaped LaTeX" in error for error in errors))
        self.assertTrue(any("unbalanced" in error for error in errors))

    def test_math_in_table_fails(self):
        errors = digest.lint_markdown_math("| 指标 | $AUC$ |")
        self.assertTrue(any("tables" in error for error in errors))

    def test_github_rejected_operatorname_fails(self):
        errors = digest.lint_markdown_math(
            "```math\n\\operatorname{SNIPS}=1\n```"
        )
        self.assertTrue(any("operatorname" in error for error in errors))
        self.assertEqual(
            [], digest.lint_markdown_math("```math\n\\mathrm{SNIPS}=1\n```")
        )

    def test_kl_mopd_needs_markdown_protection_even_when_tex_is_valid(self):
        tex = (r"\mathbb E_{x,\;y\sim\pi_\theta}"
               r"\sum_{t=1}^{T}\sum_{j\in\{c,v\}}\alpha_{j,t}"
               r"D_{\mathrm{KL}}\!\left(\pi_\theta(\cdot\mid x,y_{<t})"
               r"\,\Vert\,\pi_j(\cdot\mid x,y_{<t})\right)")
        self.assertEqual([], digest.validate_math_syntax([{"tex": tex, "display": True}]))
        self.assertTrue(digest.lint_markdown_math("$$\n" + tex + "\n$$"))
        self.assertTrue(digest.lint_markdown_math("```math\n" + tex + "\n```"))
        fixed = tex.replace("<", r"\lt ")
        self.assertEqual([], digest.lint_markdown_math("```math\n" + fixed + "\n```"))

    def test_html_sensitive_tex_fails_in_every_math_container(self):
        # The browser turns y_{<t} into y_{ before MathJax sees it, although
        # KaTeX accepts the original source. Code fences do not prevent this.
        for tex in (r"y_{<t}", r"x<y", r"\text{<b>word</b>}"):
            self.assertEqual([], digest.validate_math_syntax([{"tex": tex, "display": True}]))
            for wrapper in ("```math\n%s\n```", "~~~math\n%s\n~~~", "$`%s`$", "$%s$"):
                with self.subTest(tex=tex, wrapper=wrapper):
                    self.assertTrue(digest.lint_markdown_math(wrapper % tex))
        for wrapper in ("```math\n%s\n```", "~~~math\n%s\n~~~", "$`%s`$", "$%s$"):
            self.assertEqual([], digest.lint_markdown_math(wrapper % r"y_{\lt t}"))

    def test_html_entities_fail_without_rejecting_tex_alignment(self):
        for tex in ("x &lt; y", "x &#60; y", "x &#x3c; y", "x &amp; y"):
            self.assertTrue(digest.lint_markdown_math("```math\n" + tex + "\n```"))
        tex = r"\begin{aligned}x &\lt y\end{aligned}"
        self.assertEqual([], digest.lint_markdown_math("```math\n" + tex + "\n```"))

    def test_math_fences_are_parsed_and_must_be_closed(self):
        for tex in (r"\frac{x}{", r"\thisMacroDoesNotExist{x}"):
            self.assertTrue(digest.lint_markdown_math("```math\n" + tex + "\n```"))
        self.assertTrue(digest.lint_markdown_math("```math\nx^2\n"))
        self.assertEqual([], digest.lint_markdown_math("~~~math\nx^2\n~~~"))

    def test_ordinary_code_does_not_trigger_math_checks(self):
        text = "````markdown\n```math\n\\badMacro{x}\n```\n$$\n````\n`$not math`"
        self.assertEqual([], digest.lint_markdown_math(text))

    def test_row_break_is_protected_from_github_line_end_escaping(self):
        tex = "\\begin{cases}\nx, & x > 0,\\\\\n0, & x \\le 0.\n\\end{cases}\n"
        self.assertTrue(digest.lint_markdown_math("```math\n" + tex + "```"))
        protected = tex.replace("\\\\\n", "\\\\[0pt]\n")
        self.assertEqual([], digest.lint_markdown_math("```math\n" + protected + "```"))

    def test_protected_inline_is_validated_and_unsafe_plain_inline_rejected(self):
        tex = r"A=\{q_1,\ldots,q_m\}"
        self.assertTrue(digest.lint_markdown_math("$" + tex + "$"))
        self.assertEqual([], digest.lint_markdown_math("$`" + tex + "`$"))
        self.assertTrue(digest.lint_markdown_math(r"$`\badMacro{x}`$"))
        self.assertTrue(digest.lint_markdown_math(r"| 值 | $`x`$ |"))


class ReviewAssemblyTests(unittest.TestCase):
    def test_nested_method_headings_are_allowed(self):
        self.assertEqual([], digest.validate_review_structure(review("### 训练\n\n训练细节。\n\n### 服务\n\n服务细节。")))

    def test_section_headings_are_labelled_with_optional_point(self):
        good = ("导读。\n\n## 问题与洞察｜缓存前缀而不是最终名单\n\n正文\n\n"
                "## 关键方法｜按查询定缓存深度，再按预算选分支\n\n正文\n\n### ReuseCut：按覆盖决定缓存深度\n\n细节\n\n"
                "### BudgetCut：在预算内选分支\n\n细节\n\n## 线上收益\n\n正文\n\n## 适用边界\n\n正文")
        self.assertEqual([], digest.validate_review_structure(good))
        cases = {
            "repeated method": good.replace("### BudgetCut：在预算内选分支", "## 关键方法｜BudgetCut 选分支"),
            "free": good.replace("## 问题与洞察｜缓存前缀而不是最终名单", "## 不是缓存结果，而是缓存接下来往哪搜"),
            "question": good.replace("按查询定缓存深度，再按预算选分支", "到底共享几层？"),
            "long": good.replace("按查询定缓存深度，再按预算选分支", "ReuseCut 根据历史覆盖率的置信下界逐层决定每个查询能缓存多深"),
            "order": good.replace("## 适用边界\n\n正文", "").replace("## 线上收益", "## 适用边界\n\n正文\n\n## 线上收益"),
            "missing": good.replace("## 线上收益\n\n正文\n\n", ""),
            "repeat": good + "\n\n## 适用边界\n\n再写一次",
        }
        for name, body in cases.items():
            with self.subTest(name=name):
                self.assertTrue(digest.validate_review_structure(body))

    def test_method_depth_counts_sub_sections_but_not_headings_or_images(self):
        from review import METHOD_MIN_CHARS, method_characters, validate_review_depth
        body = ("## 问题与洞察\n\n" + "问" * 900 + "\n\n## 关键方法｜两步\n\n" + "甲" * 200
                + "\n\n### 很长很长的细分标题\n\n![图](assets/a.png)\n\n" + "乙" * 100
                + "\n\n```math\nx + y\n```\n\n### 第二步\n\n" + "丙" * 150 + "\n\n## 线上收益\n\n" + "丁" * 900)
        self.assertEqual([], digest.validate_review_structure(body))
        self.assertEqual(200 + 100 + len("```mathx+y```") + 150, method_characters(body))
        self.assertTrue(validate_review_depth(body))
        self.assertEqual([], validate_review_depth(body.replace("丙" * 150, "丙" * METHOD_MIN_CHARS)))
        self.assertTrue(validate_review_depth(review()))

    def test_edition_caps_priority_one_at_half(self):
        from edition import validate_edition
        self.assertEqual([], validate_edition([1, 1, 1, 2, 2, 2, 3]))
        self.assertEqual([], validate_edition([1]))
        self.assertEqual([], validate_edition([1, 2]))
        errors = validate_edition([1, 1, 1, 1, 1, 2, 2])
        self.assertIn("5 of 7 papers have priority 1; at most 3", errors[0])
        self.assertTrue(validate_edition([1, 1, 2]))

    def test_every_review_needs_a_figure_even_with_an_omission_reason(self):
        errors = digest.validate_figures(review(), {"selected_figures": [],
                                                    "figure_omission_reason": "图太密，缩放后看不清"}, Path("."))
        self.assertTrue(any("at least one original PDF figure" in error for error in errors))

    def test_top_level_heading_is_rejected(self):
        self.assertTrue(digest.validate_review_structure("# 手写标题\n\n" + review()))

    def test_review_contract_and_local_figure(self):
        with tempfile.TemporaryDirectory() as directory:
            figure = Path(directory) / "architecture.png"
            Image.new("RGB", (8, 8), "white").save(figure)
            body = review(
                "先看整体数据流。\n\n"
                f"![集合预测与动态检索架构]({figure.name})\n\n"
                "编码器产生候选兴趣，匹配目标负责去重，存在概率控制在线查询数量。"
            )
            manifest = {"selected_figures": [{"path": str(figure)}]}
            self.assertEqual([], digest.validate_review_structure(body))
            self.assertEqual([], digest.validate_figures(body, manifest, Path(directory)))

    def test_information_card_is_not_allowed_in_review_source(self):
        body = "## 📄 论文信息\n\n手写信息卡。\n\n" + review()
        errors = digest.validate_review_structure(body)
        self.assertTrue(any("information card" in error for error in errors))

    def test_merged_evidence_paragraph_is_allowed(self):
        body = review().replace("\n\n对比基线", " 对比基线").replace("\n\n线上实验收益", " 线上实验收益")
        self.assertEqual([], digest.validate_review_structure(body))

    def test_unregistered_local_figure_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            registered = Path(directory) / "architecture.png"
            unregistered = Path(directory) / "result.png"
            registered.write_bytes(b"png")
            unregistered.write_bytes(b"png")
            body = review(
                f"![架构图]({registered.name})\n\n![结果图]({unregistered.name})\n\n图示说明。"
            )
            errors = digest.validate_figures(
                body, {"selected_figures": [{"path": str(registered)}]}, Path(directory)
            )
        self.assertTrue(any("not registered in manifest" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
