# 题库 2.0 后续开发清单

初次核对日期为 2026-12-10，代码基线为 `codex/question-bank-redesign` 分支的 `c90b02639`。需求来自 `question_bank_review_and_proposal.md` 的三阶段路线图与 `phase1_implementation_plan.md` 的一期定稿。2026-12-11 已按下表补齐一期收尾及回归测试。

**2026-12-14 进度**　一期、二期和三期路线图列出的功能均已在当前工作区实现并完成本地专项验证。三期最后两项涉及自定义课程与专题学习联动、多小问和离线导出。新版本运行前需更新题库模块依赖，使用入口和限制见[练习指南](PRACTICE.md)。

## 三期开发记录

- **多小问与题库导出**　每问独立保存题干、选项、答案、分值、解析和知识点。题库以整题组织复习，组卷时可按比例调整每问分值。试卷保留开卷时的题目与答案，交卷前不返回答案。自评或 AI 批阅只更新待批小问。题库和练习单共用打印预览中的导出入口。[数据结构](../deeptutor/services/practice/parts.py) · [导出服务](../deeptutor/services/practice/exporting.py) · [评分测试](../tests/api/test_practice_multipart.py) · [导出测试](../tests/api/test_practice_export.py)

- **样卷验收**　使用 [College Board 2024 AP Calculus AB 第 3 题及评分指南](https://apcentral.collegeboard.org/media/pdf/ap24-sg-calculus-ab.pdf#page=9) 的中文改编题，按方程重绘方向场。3 个小问分别占 1、3、5 分。Word 打开试卷和解析册后分别识别 5 和 10 个可编辑公式，各含一幅图。XeLaTeX 编译两份源文件成功，Word 和 LaTeX 的试卷与解析册均各一页。用 Anki 26.11 导入器两次导入同一牌组，均保留 3 张卡和 1 张共享图片。自动化回归另用自制三角形题验证试卷与解析分离。

- **课程联动修复**　补齐课程标识的持久化，修复单章目录识别、重复进入同一专题以及专题测验章节回写。重放同一次复习请求时返回原联动回执，不重复增加遗忘次数。

- **本地专项回归**　题库、会话、路由及契约相关的 35 个后端测试文件共 473 项通过，专题学习相关的 14 个文件共 355 项通过。前端 `npm run test:unit -- practice- question-bank quiz- chat-messages` 共 21 个文件、127 项通过。TypeScript、Ruff、ESLint、接口契约、依赖清单同步、前后端架构与语言键一致性检查通过。使用隔离数据库，AI 批阅使用模拟响应。以上为本地验证，尚未在运行中的用户实例上升级或验收。

- **自定义课程树与 MasteryPath 双向联动**　支持声明式大纲／JSON、文件上传（`.md`／`.txt`／`.json`／`.csv`／`.tsv`）及从任意可访问知识库（文件夹、Markdown 标题、PDF 书签与目录页）提取课程树，重排、插入章节或微调标题时保留稳定层级章节 ID（`{subject}-{vol}-{chap}.{sec}`）。薄弱章／节可从学情热力树或题库目录一键携带待解决错题创建或复用 MasteryPath 专题并映射至带 `curriculum_section_id` 的同一知识点；题库练习提交实时写入 MasteryPath 对应知识点的记忆状态，MasteryPath 内测验自动回填 `textbook_section_id`，知识点达标与整专题通关后自动延展关联题的 FSRS-5 稳定性与复习间隔（遵循目标保持率、负载均衡及顽固题变式门禁）。[自定义课程](../deeptutor/services/practice/custom_curriculum.py) · [双向联动](../deeptutor/services/practice/mastery_bridge.py) · [课程管理界面](../web/components/space/question-bank/CurriculumManagerDialog.tsx) · [专项测试](../tests/api/test_practice_custom_curriculum_and_mastery.py)

- **二期收尾**　修正同题重新导入导致遗忘次数虚高的问题。原题答对、后来模考失分时，回流后保留原答案并在题库、材料、聊天诊断和看板中按错题计数。同步相似题查询、查重决策、学情字段和复习计划的前后端接口契约。[错题回流测试](../tests/api/test_practice_exam_mistakes.py)
- **调度与历史迁移**　按时间顺序重放完整评级，保留原到期时间和请求回执。已有记录不全时延后到下次评级再估算。六次同日和跨日评级的稳定性、难度与 [py-fsrs 5.1.3](https://github.com/open-spaced-repetition/py-fsrs/blob/v5.1.3/fsrs/fsrs.py) 逐次对照。保持率采用默认参数估算，未做个人参数拟合。[调度测试](../tests/api/test_practice_review_plan.py)
- **复习计划**　在隔离题库的桌面和手机尺寸页面检查了设置与保存。将目标设为 94%、新题上限设为 5，选择 3 天后的考试及一个含 6 道已复习题的章，当天可练 2 题。取消考试后当天可练恢复到 0，未作答题的下一次复习时间恢复原值，保持率与新题上限保留。[设置界面](../web/components/learning/practice/ReviewPlanPanel.tsx) · [设置测试](../web/tests/practice-review-plan.spec.tsx)
- **顽固题验证**　浏览器实测遗忘 3 次的母题。独立答对母题后，旧的变式通过记录不能解除待解决状态。再次独立答对关联变式后，母题变为已解决，复习次数、到期时间均未重写。测试另覆盖答错后重试、用了提示、自评、缺少变式、改题、重判和关闭开关。[验证逻辑](../deeptutor/services/practice/transfer.py) · [接口测试](../tests/api/test_practice_transfer.py) · [练习流程测试](../web/tests/practice-workflow.spec.tsx)

**调度与变式验证阶段的专项验收**　在隔离环境中，题库、练习、会话存储、聊天协议和接口契约共 32 个后端测试文件、451 项通过，另有 5 个日历测试文件、56 项通过。前端 `npm run test:unit -- practice- question-bank quiz- chat-messages` 共 20 个文件、121 项通过。TypeScript、前后端架构、接口契约、语言键一致性以及相关文件的 Ruff 和 ESLint 检查通过。真实页面验收使用合成题库和本地客观题判分，未连接真实模型或用户数据库。

## 二期开发记录

- **题单与快照**　旧题单自动补齐分值和版本。归档来源的题目在编辑期间保留原分值，恢复后重新显示。归档、恢复或删除与编辑并发时，旧版本提交返回 409。已在隔离环境用浏览器把单题分值改为 2.5，建议用时设为 12 分钟，开卷后将题库答案从 A 改为 B，从历史重开旧卷选择 A，得到 2.5 分及原解析。[题单回归](../tests/api/test_editable_practice_sets.py) · [快照回归](../tests/api/test_practice_papers.py)
- **网页与聊天组卷**　「学习空间 → 题库 → 练习单 → 智能组卷」与聊天工具 `question_bank(action="assemble_set")` 共用组卷器。支持本周错题与顽固题、薄弱错因、章节摸底及自定义蓝图。章节含下级小节，难度按权重折算整数题量，同时满足题型配额，结果列出缺口。网页和聊天卡片可进入练习及打印预览。[服务](../deeptutor/services/practice/assembler.py) · [组卷表单](../web/components/space/question-bank/PracticeSetAssembler.tsx) · [聊天卡片](../web/features/chat/messages/PracticeSetCards.tsx)
- **补题规则**　先选原题，按用户选择追加关联变式。明确启用 AI 补题后，保存时才尝试补足剩余缺口，单次上限 5 题，模型等待时间合计 120 秒。模型输出经过题型、难度、答案及解析等校验，生成失败时保留已有题目并提示剩余缺口。[补题实现](../deeptutor/services/practice/assembly_variants.py) · [模拟模型测试](../tests/services/test_practice_assembly_variants.py)
- **组卷验收**　隔离题库中申请 2 题只匹配 1 题，浏览器显示缺口，能保存该题、开练、打印并切换答案。验证了移动端链接、联合配额、周一跨时区、归档恢复和请求取消后重试。两个请求同时生成同一变式时，合计新增一题，重复保存保留已存在的作答记录。
- **模考验收**　浏览器中主动交卷后，报告显示 0/1 分、1 道失分题，加入错题本 1 题。另开一份 1 分钟限时卷，选对答案并标记存疑，刷新后答案、标记和剩余时间均保留，到时自动锁卷并显示 1/1 分。接口测试覆盖选择、多空填空和手写图混合卷、并发保存、超时锁卷、重复交卷、自评与 AI 批阅，以及原题已变更时跳过回流。
- **交卷后批阅**　客观题和可判定的填空题自动计分。其余题目可自评、逐题 AI 批阅或由用户发起整卷批阅。每卷最多并发 3 题，单题失败可重试，已出分的题不会重复批阅。报告按失分题汇总错因，多标签分别计数，单列未标注的题。错题回流后立即可练，后续评级进入 FSRS-5 排期。
- **AI 验收边界**　隔离环境未配置真实模型，AI 补题和批阅使用模拟模型响应。批阅前通过数据库协调同题并发请求，单次模型调用限时 120 秒。请求失败或取消可重试，进程意外退出留下的占用记录在 180 秒后失效，迟到的批阅结果不能覆盖自评或新请求的结果。
- **导入查重与混合检索**　公共模块规范化等价 LaTeX 写法（如 `\dfrac`/`\tfrac`/`\frac12`、修饰性 `\left`/`\right`、单字符上下标花括号及全半角符号），同时保留数值与运算符差异（如 `\cdot` 与 `\times`、不同参数），防止把变式误合并为原题。表格和 PDF/照片预览均识别已有同题与骨架近似题（Shingle Jaccard ≥ 0.85），区分「合并为同题新错次」「作为变式保存」「合并到已有题目」与「作为独立新题保存」。题库建立 `notebook_entries_fts`（FTS5 全文、中日韩二三元组与数学概念桥接词）和 `notebook_entry_embeddings` 语义向量表，按 RRF 融合排序，支持自然语言搜题及题卡一键「找同类题」（关闭筛选返回原列表与页码）。[查重实现](../deeptutor/services/practice/similarity.py) · [混合检索](../deeptutor/services/practice/search_index.py) · [查重与检索回归](../tests/api/test_question_bank_dedup_and_hybrid_search.py)
- **学情看板 2.0**　在保留 7／30／90 天活动与来源统计的基础上，交付按学科→章→节汇总的章节掌握热力树、六维错因近 30 天趋势（对比前 30 天增减与逐日分布）及遗忘至少 3 次（`lapses >= 3`）的顽固错题 Top 10（附一键「AI 图文讲题」弹窗与单题重练入口）。首次正确率明确披露覆盖题数、未作答题数及早期多次覆盖排除记录数；错因趋势严格按首次出错、复导入错次及失败/半对复习提交的真实事件日期统计，题目编辑不篡改历史错因日期；三期已增加基于完整复习状态的预计记忆保留率及覆盖题数。[统计聚合](../deeptutor/services/practice/analytics.py) · [看板组件](../web/components/learning/practice/PracticeInsights.tsx) · [看板回归](../tests/api/test_practice_analytics_v2.py)

## 二期完整验收记录（2026-12-14）

后端专项回归 **410 项通过**（24 个测试文件），覆盖题库、导入查重、混合检索、练习、学情看板 2.0、模考、会话存储、路由契约和回合协议。Windows 迁移测试在移动旧库前显式关闭建库连接，并验证旧记录随库保留。前端 `npm run test:unit -- practice- question-bank quiz- chat-messages` 共 **19 个文件、113 项通过**。TypeScript、相关文件 ESLint 和 Ruff、前后端架构边界、接口契约以及语言键一致性检查通过。模考 30 条文案及查重／检索／看板新增的 35 条文案均覆盖全部 13 种语言。

以上是专项验收。全仓另有既有的 Windows 命令工具、可选 arXiv 依赖、Node 称谓及 PDF 提示测试问题。全量翻译审计仍有 8 种语言各缺 150 条既有文案。

## 一期已落地的能力

| 用户能做什么 | 当前实现与入口 |
| --- | --- |
| 修正 OCR 题干、题型、选项、标准答案、解析、难度和错因，在需要时按新答案重判 | 已有全字段编辑弹窗，教材章节可在题卡上改，默认保留原作答。见[编辑器](../web/components/space/question-bank/QuestionEntryEditor.tsx)、[更新接口](../deeptutor/api/routers/question_notebook.py#L567)。 |
| 从母题找到变式、按梯度练习 | 旧变式按来源回填母题，新变式写入谱系。题卡批量加载母子摘要，变式弹窗支持保存选中题并开练。母题过关后可自选追加一道未掌握变式。见[谱系迁移与查询](../deeptutor/services/session/sqlite_store.py#L617)、[变式弹窗](../web/components/space/question-bank/QuestionVariantsDialog.tsx)、[练习页](../web/components/learning/practice/PracticeSession.tsx#L420)。 |
| 练习中判题、看提示、提交手写过程 | 客观题和可识别的数学填空先走本地判题，支持多选漏选、多空部分正确。其余文字或图片作答可流式 AI 批阅，也可自评。两级提示、评级限制与复习事件已接入；判错限 Again，部分正确或使用提示最高 Hard。见[判题](../deeptutor/services/practice/answers.py#L351)、[练习交互](../web/components/learning/practice/PracticeSession.tsx#L329)、[提交事务](../deeptutor/services/practice/storage.py#L523)。 |
| 根据错因、教材范围安排今天的复习，或从聊天调用题库 | 队列支持分类、章节及其后代、错因、难度，支持逾期优先或顽固优先。首页提供分类、章、错因和排序控件。启用 questions 后，空库纯文本聊天可记录第一题；`diagnose`、`generate_variants` 及中英文工具提示均已实现。见[队列](../deeptutor/services/practice/storage.py#L375)、[筛选栏](../web/components/learning/practice/TodayReviewFilters.tsx)、[Agent 工具与测试](../tests/tools/test_question_bank_tool_v2.py)。 |

## 一期收尾与验收

| 项目 | 已交付 | 回归验收 |
| --- | --- | --- |
| 1. 填空题等价判定 | 本地精确比较受支持的有理系数多项式，处理变量消去和科学计数法。含变量分母、根式等需要定义域的表达式可转 AI 或自评。 | `x-x+1` 与 `1` 判对；`x/x` 与 `1` 保留给后续判定。[判题用例](../tests/services/test_practice_answers_v2.py) |
| 2. 编辑后的版本与提示缓存 | 内容编辑使旧版练习失效，包括尚未开始复习的题。提示与母题分析校验其生成依据，升级后按需重新生成旧缓存。 | 逐字段改变内容后，旧版本提交返回 409；重复保存相同内容时版本不变。修改答案、解析或母题分析后，新提示使用最新内容。[编辑与旧库迁移](../tests/api/test_practice_lineage_and_edit.py) · [提示缓存](../tests/api/test_practice_hints_and_review_gates.py) |
| 3. 筛选预览与实际开练题量 | 两个练习入口共用轻量计数接口，与实际队列使用相同过滤条件。分别显示匹配总数和本轮题量。 | 21 道和 101 道匹配题均显示真实总数，默认各取 20 道开练。[队列接口测试](../tests/api/test_practice.py) · [筛选栏测试](../web/tests/practice-review-filters.spec.tsx) |
| 4. 带筛选时从变式返回母题 | 点击子题徽章进入完整题族，母题排在首位，关闭后恢复原先的筛选和页码。 | 从「困难」错题打开「中等」母题，关闭后回到原难度；一页只能容纳一题时仍优先显示母题。[题族交互测试](../web/tests/question-bank-variants.spec.tsx) |
| 5. 统一诊断口径与使用说明 | 浏览器聊天把本地时区传给题库诊断，未传时区的旧客户端沿用 UTC。顽固题 Top 5 的条件为复习遗忘至少两次。练习指南已同步编辑、判题、提示、评级和时间间隔。 | 用跨本地午夜的记录对齐练习页与 Agent 的逾期数及当日复习数，区分原题作答次数和复习遗忘次数。[诊断测试](../tests/tools/test_question_bank_tool_v2.py) · [使用说明](PRACTICE.md) |

## 二期（P1）交付顺序

| 工作包 | 可复用的实现 | 交付状态与验收样例 |
| --- | --- | --- |
| 1. 可编辑题单与试卷快照（已交付） | 题单支持增删、拖动和键盘排序、分值、建议用时、蓝图元数据及并发编辑校验。每次开卷有独立的试卷链接和历史记录。[题单存储](../deeptutor/services/practice/sets.py) · [试卷快照](../deeptutor/services/practice/papers.py) | 开卷后修改原题答案、原题单分值或顺序，或删除原题、题单，旧卷仍显示原题面，使用开卷时的答案和分值核对。重复发送同一开卷请求会返回同一份卷。[试卷回归](../tests/api/test_practice_papers.py) · [网页入口回归](../web/tests/practice-paper.spec.tsx) |
| 2. 蓝图组卷与聊天入口（已交付） | 组卷器读取可见题目、错因和复习状态，已接入网页与聊天。[题库工具](../deeptutor/tools/question_bank.py) | 覆盖配额冲突、题源不足、可选变式、保存重试和打印。见上方开发记录及[接口回归](../tests/api/test_practice_assembly.py)。 |
| 3. 限时模考与交卷报告（已交付） | [模考存储](../deeptutor/services/practice/exams.py)负责截止时间、草稿版本、交卷与历史记录。[答题界面](../web/components/learning/practice/ExamSession.tsx)提供跳题、存疑、手写图、交卷报告和逐题批阅。 | 交卷后可选择失分题立即复习，原题作答与历史次数保留，重复导入不会重置进度。[交卷回归](../tests/api/test_practice_exams.py) · [评分回归](../tests/services/test_practice_exam_grading.py) · [错题回流](../tests/api/test_practice_exam_mistakes.py) · [前端回归](../web/tests/practice-exam.spec.tsx) |
| 并行 A. 导入查重与混合检索（已交付） | 抽取数学写法规范化与骨架 Shingle 相似度模块，建立 `notebook_entries_fts` 与 `notebook_entry_embeddings` 增量索引及 RRF 融合排序。[查重模块](../deeptutor/services/practice/similarity.py) · [混合索引](../deeptutor/services/practice/search_index.py) · [表格查重预览](../web/components/learning/practice/PracticeImport.tsx) · [PDF 查重预览](../web/components/space/question-bank/PdfQuestionEditor.tsx) | 同一题不同 LaTeX 写法默认合并，仅改参数的近似题默认「作为变式保存」并关联母题谱系，可在预览中逐题改选；支持自然语言搜题与题卡「找同类题」并返回原筛选。[后端回归](../tests/api/test_question_bank_dedup_and_hybrid_search.py) · [前端回归](../web/tests/practice-phase2-search-and-insights.spec.tsx) |
| 并行 B. 学情看板 2.0（已交付） | 在每日活动统计下扩展章节掌握热力树、六维错因近 30 天趋势和顽固错题 Top 10。[统计服务](../deeptutor/services/practice/analytics.py) · [看板界面](../web/components/learning/practice/PracticeInsights.tsx) | 展示章／节首次正确率及历史覆盖范围说明（未作答与早期多次覆盖记录单列排除，预计记忆保留率按已有记忆状态的题目加权汇总）；错因趋势按真实事件日期统计；`lapses >= 3` 顽固题 Top 10 提供一键 AI 讲题弹窗与单题重练。[后端回归](../tests/api/test_practice_analytics_v2.py) · [前端回归](../web/tests/practice-phase2-search-and-insights.spec.tsx) |

## 三期（P2）交付范围与依赖

| 工作包 | 实现与依赖 | 验收条件 |
| --- | --- | --- |
| FSRS-5、队列负载均衡与考前冲刺（已交付） | [调度器](../deeptutor/services/practice/scheduler.py)根据实际评级和间隔更新记忆状态。[复习计划](../deeptutor/services/practice/review_plan.py)负责旧记录迁移、日期分散与冲刺范围。 | 支持 70% 至 99% 的目标保持率、每日新题上限、按章节或全库排程。已覆盖重复升级、缺失历史、跨夏令时午夜、版本冲突、冲刺到期与取消。 |
| 顽固题迁移验证（已交付） | 可在复习计划中开启。对累计遗忘至少 3 次的未解决母题，独立答对母题后仍需独立通过一道直接关联变式。[复习提交](../deeptutor/services/practice/storage.py) | 通过验证自动解除未解决状态。失败、暂时跳过和无可用变式时保留待解决状态。关闭验证后恢复原手动标记流程。 |
| 自定义课程树与 MasteryPath 双向联动（已交付） | 数学目录已内置，启用知识库且有相应教材目录时可加载物理、化学及其他学科，并支持工作空间自定义课程树与专题联动。[课程目录](../deeptutor/services/practice/curriculum.py) · [自定义课程](../deeptutor/services/practice/custom_curriculum.py) · [专题桥接](../deeptutor/services/practice/mastery_bridge.py) · [题卡](../web/components/space/question-bank/QuestionCard.tsx) | 支持声明式课程、上传或从任意知识库目录生成课程树，保留稳定章节 ID。薄弱章节可携错题进入专题学习，专题通关后调整关联题复习频率，两个方向均反映到同一知识点。[后端回归](../tests/api/test_practice_custom_curriculum_and_mastery.py) · [前端回归](../web/tests/practice-curriculum-and-mastery.spec.tsx) |
| 多小问与题库导出（本地验收通过） | [导入](../deeptutor/services/practice/importing.py) · [分问作答](../web/components/learning/practice/QuestionParts.tsx) · [打印预览与导出](../web/components/space/question-bank/QuestionPrintPreview.tsx) | 支持逐问编辑、独立计分、试卷快照及按问批阅。带图和公式的改编真题已完成 Anki 牌组、Word／LaTeX 试卷和独立解析册的导出验证。 |

## 一期验收记录（2026-12-11）

判题、版本迁移、缓存、队列、Agent 工具和回合协议等后端专项测试共 319 项通过。题库、练习、测验和聊天客户端的 14 个 Vitest 文件共 73 项通过。旧库升级使用临时 SQLite 数据库，提示生成使用模拟模型响应。

前端全量 Node 测试另有 3 项失败，已在改动前的 `c90b02639` 复现。涉及德语与匈牙利语的称谓，以及 PDF 导入页按钮的提示写法。全仓翻译审计也仍有历史缺项，本轮新增的两条题量文案已覆盖全部 13 种界面语言。

## 初次核查记录（2026-12-10）

在上述分支上运行了与判题、编辑、谱系、提示、复习、题库 API 和 Agent 相关的 11 个 pytest 文件，**222 项通过**。前端运行 `npm run test:unit -- question-bank practice- quiz-`，**13 个文件、66 项通过**。另用临时 SQLite 和 PATCH 接口检查了单字段编辑的版本变化，并直接调用判题函数验证了变量消去样例。本次未进行真实多模态模型、浏览器端到端或全仓回归验收。
