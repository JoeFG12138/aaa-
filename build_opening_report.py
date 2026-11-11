from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor


OUT = Path(r"D:\AAA课题\肿瘤抗原肽分类与证据整理_Agent_开题报告初稿.docx")


def set_cell_shading(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_border(cell, color="D9D9D9", size="6"):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        tag = "w:" + edge
        element = borders.find(qn(tag))
        if element is None:
            element = OxmlElement(tag)
            borders.append(element)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), size)
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), color)


def set_cell_margins(cell, top=90, start=110, bottom=90, end=110):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for m, v in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn("w:" + m))
        if node is None:
            node = OxmlElement("w:" + m)
            tc_mar.append(node)
        node.set(qn("w:w"), str(v))
        node.set(qn("w:type"), "dxa")


def set_repeat_table_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)


def add_page_number(paragraph):
    run = paragraph.add_run()
    fld_char1 = OxmlElement("w:fldChar")
    fld_char1.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    fld_char2 = OxmlElement("w:fldChar")
    fld_char2.set(qn("w:fldCharType"), "end")
    run._r.append(fld_char1)
    run._r.append(instr)
    run._r.append(fld_char2)


def set_run_font(run, name="宋体", size=12, bold=False, color="000000"):
    run.font.name = name
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), name)
    run._element.get_or_add_rPr().rFonts.set(qn("w:ascii"), name)
    run._element.get_or_add_rPr().rFonts.set(qn("w:hAnsi"), name)
    run.font.size = Pt(size)
    run.bold = bold
    run.font.color.rgb = RGBColor.from_string(color)


def add_text(p, text, bold=False, size=12, name="宋体", color="000000"):
    r = p.add_run(text)
    set_run_font(r, name=name, size=size, bold=bold, color=color)
    return r


def add_body(doc, text, indent=True, first_line=True, space_after=6):
    p = doc.add_paragraph(style="Body Text")
    p.paragraph_format.first_line_indent = Cm(0.74) if first_line and indent else Cm(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.35
    add_text(p, text)
    return p


def add_bullet(doc, text, level=0):
    p = doc.add_paragraph(style="List Bullet" if level == 0 else "List Bullet 2")
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.line_spacing = 1.25
    add_text(p, text)
    return p


def add_heading(doc, text, level=1):
    style = "Heading %d" % min(level, 3)
    p = doc.add_paragraph(style=style)
    p.paragraph_format.keep_with_next = True
    add_text(p, text, bold=True, size={1: 15, 2: 13, 3: 12}[min(level, 3)], name="黑体")
    return p


def add_table(doc, headers, rows, widths=None, font_size=9.5):
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    hdr = table.rows[0]
    set_repeat_table_header(hdr)
    for i, text in enumerate(headers):
        cell = hdr.cells[i]
        if widths:
            cell.width = Cm(widths[i])
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        set_cell_shading(cell, "1F4E78")
        set_cell_border(cell)
        set_cell_margins(cell)
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        add_text(p, text, bold=True, size=font_size, color="FFFFFF")
    for ridx, row in enumerate(rows):
        cells = table.add_row().cells
        for i, value in enumerate(row):
            cell = cells[i]
            if widths:
                cell.width = Cm(widths[i])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            set_cell_border(cell)
            set_cell_margins(cell)
            if ridx % 2 == 1:
                set_cell_shading(cell, "F3F7FA")
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.15
            add_text(p, str(value), size=font_size)
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return table


def add_reference(doc, idx, text):
    p = doc.add_paragraph(style="Body Text")
    p.paragraph_format.left_indent = Cm(0.6)
    p.paragraph_format.first_line_indent = Cm(-0.6)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.line_spacing = 1.2
    add_text(p, f"[{idx}] {text}", size=10)


doc = Document()
sec = doc.sections[0]
sec.top_margin = Cm(2.5)
sec.bottom_margin = Cm(2.5)
sec.left_margin = Cm(2.8)
sec.right_margin = Cm(2.5)
sec.header_distance = Cm(1.2)
sec.footer_distance = Cm(1.3)

styles = doc.styles
styles["Normal"].font.name = "宋体"
styles["Normal"]._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
styles["Normal"].font.size = Pt(12)
styles["Body Text"].font.name = "宋体"
styles["Body Text"]._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
styles["Body Text"].font.size = Pt(12)
for sname, size in (("Heading 1", 15), ("Heading 2", 13), ("Heading 3", 12)):
    styles[sname].font.name = "黑体"
    styles[sname]._element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
    styles[sname].font.size = Pt(size)
    styles[sname].font.bold = True
    styles[sname].font.color.rgb = RGBColor(0, 0, 0)

header = sec.header.paragraphs[0]
header.alignment = WD_ALIGN_PARAGRAPH.CENTER
add_text(header, "郑州大学  生物医学工程  硕士学位论文开题报告（初稿）", size=9, color="666666")
footer = sec.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
add_text(footer, "第 ", size=9, color="666666")
add_page_number(footer)
add_text(footer, " 页", size=9, color="666666")

# Cover page
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_before = Pt(55)
add_text(p, "郑州大学", bold=True, size=22, name="黑体")
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
add_text(p, "生物医学工程学术学位硕士研究生", bold=True, size=18, name="黑体")
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_before = Pt(48)
add_text(p, "硕士学位论文开题报告", bold=True, size=24, name="黑体")
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_before = Pt(34)
add_text(p, "肿瘤抗原肽来源分类与证据可追溯整理 Agent 的构建及初步验证", bold=True, size=19, name="黑体")
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_before = Pt(55)
add_text(p, "学位类型：学术学位硕士", size=13)
for label in ("研究生姓名：[待填写]", "学号：[待填写]", "专业：生物医学工程", "研究方向：[待填写]", "指导教师：[待填写]", "培养单位：[待填写]"):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(8)
    add_text(p, label, size=13)
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_before = Pt(30)
add_text(p, "日期：[待填写]", size=13)
doc.add_page_break()

# Abstract
add_heading(doc, "摘要", 1)
add_body(doc, "肿瘤抗原肽是肿瘤细胞蛋白质组、非经典翻译产物或蛋白质加工过程形成的肽段，经人类白细胞抗原（human leukocyte antigen，HLA）分子结合并呈递后，可能被 T 细胞受体识别。现有肿瘤抗原和 TCR-pMHC 数据分散在论文正文、图表、补充材料、公共数据库和原始质谱数据中，肽序列、来源机制、HLA 信息、实验结果及证据定位往往不能保持明确对应关系，限制了数据复用和结果比较。")
add_body(doc, "本课题拟面向肿瘤研究人员，构建一个以肽主记录和实验观察子记录为核心的数据整理 Agent。系统以 HLA 结合肽为基本对象，HLA-I 为主要范围，兼顾 HLA-II；允许纳入计算预测和外源合成肽实验记录，但通过独立证据等级反映其有限的天然呈递证据。肽来源暂按两级体系进行分类：基因突变来源下设点突变和移码突变，非基因突变来源下设蛋白质特异性或翻译后修饰、非编码区或隐匿阅读框编码、经典蛋白编码区来源。")
add_body(doc, "Agent 完成文献检索、全文获取、初筛、字段抽取、证据定位和候选分类；正式数据集只接收人工确认后的记录。每项分类结论保留证据 ID、原文摘录、章节或页码或表图定位、判定理由、分类依据和审计记录。试点拟处理 30 至 50 篇原始论文，形成 100 至 300 个肽主记录及其关联实验观察，以分类一致率、证据定位正确率、关键字段完整率和冲突识别率评价系统。")
p = doc.add_paragraph()
p.paragraph_format.space_after = Pt(12)
add_text(p, "关键词：", bold=True)
add_text(p, "肿瘤抗原肽；HLA；TCR-pMHC；免疫肽组学；文献证据；人工审核 Agent；数据可追溯性")

add_heading(doc, "Abstract", 1)
add_body(doc, "Tumor antigen peptides are peptide ligands generated from tumor-associated proteins, noncanonical translation products, or protein processing events and presented by human leukocyte antigen molecules for T-cell recognition. This project proposes a human-in-the-loop curation agent for classifying and collecting HLA-binding tumor antigen peptides. The system will preserve peptide-level records, experimental observations, source evidence and audit history, while keeping candidate generation separate from formal publication. HLA class I peptides will be prioritized and class II peptides will be collected as an extension. The pilot study will evaluate classification consistency, evidence locator accuracy, field completeness and recognition of unresolved or conflicting records.", first_line=False)
p = doc.add_paragraph()
p.paragraph_format.space_after = Pt(12)
add_text(p, "Keywords: ", bold=True)
add_text(p, "tumor antigen peptide; HLA; TCR-pMHC; immunopeptidomics; evidence traceability; human-in-the-loop agent")
doc.add_page_break()

# Main body
add_heading(doc, "一、研究背景与意义", 1)
add_heading(doc, "1.1 肿瘤抗原肽研究的生物医学背景", 2)
add_body(doc, "肿瘤细胞在基因组、转录组、蛋白质表达和蛋白质加工层面均可能发生变化。这些变化可使细胞产生与正常细胞不同的肽段，或改变既有蛋白的表达、加工和修饰。部分肽段经过蛋白酶体等加工过程生成后，与 HLA 分子结合并运输到细胞表面，形成 pMHC 复合物。T 细胞受体对 pMHC 的识别是抗肿瘤免疫反应的重要分子基础。")
add_body(doc, "肿瘤抗原肽的研究结果具有明显的条件依赖性。一个肽能否被 HLA 呈递，取决于 HLA 等位基因、肽加工、细胞类型和表达水平；一个肽是否被 TCR 识别，又取决于 TCR 序列、克隆背景、实验体系和读出指标。因此，肽序列、来源、HLA、TCR 和实验结果不能被压缩为一条简单的标签。")
add_heading(doc, "1.2 现有数据整理的主要问题", 2)
add_bullet(doc, "论文中的肽序列、来源基因、突变信息、HLA 等位基因和实验读出分散在不同章节、图表和补充材料中。")
add_bullet(doc, "同一肽可能对应多个 HLA、供体、克隆、样本和实验，简单按肽序列去重会丢失实验上下文。")
add_bullet(doc, "‘预测能结合 HLA’、‘外源合成肽能反应’和‘肿瘤细胞天然呈递’属于不同证据层级，现有数据表常常没有明确区分。")
add_bullet(doc, "数据库记录可以帮助发现候选关系，但记录本身不能代替原始论文、原始数据和实验定位。")
add_bullet(doc, "模型可以提高检索和抽取效率，但如果没有候选、人工确认和审计之间的边界，错误分类可能直接进入正式数据集。")
add_heading(doc, "1.3 研究意义", 2)
add_body(doc, "本研究的第一层意义是建立一种以证据和实验上下文为中心的肿瘤抗原肽整理方法，使每个肽来源分类都能回溯到原始材料。第二层意义是将肽来源分类与 HLA 呈递证据、免疫学实验结果和真实性评价分开表达，降低不同证据被混合解释的风险。第三层意义是探索人工审核式 Agent 在生物医学文献整理中的应用边界，为后续的肿瘤抗原发现、TCR 设计和免疫治疗靶点评价提供结构化数据基础。")

add_heading(doc, "二、国内外研究现状", 1)
add_heading(doc, "2.1 肿瘤抗原肽来源研究", 2)
add_body(doc, "经典肿瘤抗原可来自蛋白编码区的正常蛋白或肿瘤中过表达蛋白。肿瘤特异性新抗原常与体细胞突变有关，包括点突变、插入缺失和阅读框改变。近年来，非经典来源肽受到关注，研究者通过转录组、核糖体测序、蛋白质组学和免疫肽组学联合分析，在非编码区、隐匿 ORF 和替代阅读框中发现可被 HLA 呈递的肽。Chong 等利用整合型蛋白质组学和基因组学策略鉴定非经典 HLA 肽，说明这类来源的确认需要多个分子层面的证据共同支持。")
add_body(doc, "翻译后修饰也可能改变肽的免疫学性质，例如磷酸化位点可影响 TCR 对 pMHC 的识别，即使修饰前后 pMHC 构象或结合能力变化有限。因此，肽的氨基酸序列和其化学形式应当分别保存。")
add_heading(doc, "2.2 相关数据库和标准", 2)
add_table(doc, ["资源或标准", "主要内容", "对本课题的启示"], [
    ["VDJdb", "公开 TCR 特异性及实验注释", "可用于发现 TCR、抗原和实验关系，但需要回查原始证据"],
    ["IEDB", "抗原、表位、MHC 和 T 细胞实验数据", "适合补充表位和 assay 字段，不能替代论文级关联核对"],
    ["AIRR Standards", "Receptor 和 Reactivity 等数据对象", "提供 TCR、抗原、方法、读出和反应值的通用组织方式"],
    ["STCRDab/TCR3d", "基于结构的 TCR-pMHC 数据", "结构记录应与实验观察关联，结构存在不等于功能阳性"],
    ["免疫肽组学资源", "HLA 结合肽的质谱鉴定", "需要保留搜索数据库、FDR、谱图支持和天然呈递状态"],
], widths=[3.3, 5.3, 7.0])
add_heading(doc, "2.3 现有方法的不足", 2)
add_body(doc, "现有资源通常在某一类对象上具有优势，例如 TCR 序列、抗原表位、结合亲和力、结构或 HLA 配体，但不同资源之间的字段定义、证据边界和关联粒度并不完全一致。部分记录缺少原文定位，部分记录只保留阳性结论而忽略阴性和冲突结果，部分记录把预测结果与实验事实放在同一字段。对于需要开展肽来源分类的研究，这些问题会造成来源归因错误和证据强度误读。")

add_heading(doc, "三、研究目标与科学问题", 1)
add_heading(doc, "3.1 总体目标", 2)
add_body(doc, "建立面向 HLA 结合肿瘤抗原肽的结构化数据和人工审核式 Agent，系统整理肽的来源机制、分子形式、HLA 关联、实验观察和原始证据，形成可追溯、可复核、可版本化的候选和正式数据集，并评价 Agent 在肽来源分类与证据抽取中的有效性。")
add_heading(doc, "3.2 具体目标", 2)
for item in [
    "明确肿瘤抗原肽的纳入范围、来源分类定义、证据等级和排除规则。",
    "建立‘肽主记录－实验观察－证据条目’三级数据模型，保存字段级原始值、标准化值和不确定性。",
    "构建 Agent 文献检索、全文获取、筛选、抽取、分类和审计流程。",
    "通过人工复核评价分类一致性、证据定位准确性、字段完整性和冲突识别能力。",
    "形成试点数据集、数据字典、审核规范和版本化发布流程。",
]:
    add_bullet(doc, item)
add_heading(doc, "3.3 拟解决的科学问题", 2)
add_numbered = [
    ("问题一", "如何用来源机制、分子形式和实验上下文准确描述一条 HLA 结合肿瘤抗原肽，而不把来源分类和免疫学证据混为一个标签？"),
    ("问题二", "如何根据论文中的直接表述或可验证推断，将肽归入基因突变来源和非基因突变来源下的受控子类，并识别证据不足或冲突记录？"),
    ("问题三", "如何设计 Agent 的候选生成、人工确认和正式发布边界，使自动化提高整理效率，同时不让未经审核的分类进入正式数据集？"),
]
for k, v in add_numbered:
    p = doc.add_paragraph(style="Body Text")
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.space_after = Pt(5)
    add_text(p, k + "：", bold=True)
    add_text(p, v)

add_heading(doc, "四、研究对象与分类体系", 1)
add_heading(doc, "4.1 研究对象和范围", 2)
add_table(doc, ["范围维度", "第一版定义"], [
    ["核心对象", "论文中报告的 HLA 结合肿瘤抗原肽及其候选 HLA 结合肽"],
    ["HLA 范围", "HLA-I 为主，HLA-II 作为兼容扩展，并保留 mhc_class 字段"],
    ["证据范围", "预测、外源合成肽实验、直接 HLA 结合、免疫肽组学和天然肿瘤细胞呈递均可记录"],
    ["纳入原则", "有明确肽序列或可可靠标准化的肽实体，并能够关联论文或其他原始证据"],
    ["排除原则", "只有综述推断且无法回到原始研究、只有抗原名称而无肽序列、无法定位任何证据的记录"],
], widths=[3.5, 12.1])
add_heading(doc, "4.2 肽来源主分类", 2)
add_table(doc, ["一级分类", "二级分类", "判定含义", "典型证据线索"], [
    ["gene_mutation_derived", "point_mutation", "点突变或局部替换导致肽序列改变", "point mutation、SNV、missense、substitution"],
    ["gene_mutation_derived", "frameshift_mutation", "插入或缺失导致阅读框改变并产生新序列", "frameshift、indel、novel downstream sequence"],
    ["non_gene_mutation_derived", "protein_specific_modification", "蛋白质翻译后发生特异性化学修饰", "phosphorylation、glycosylation、modified residue"],
    ["non_gene_mutation_derived", "noncoding_region_encoded", "非编码区、隐匿 ORF 或替代阅读框被翻译", "ncRNA、UTR、cryptic ORF、alternative ORF"],
    ["non_gene_mutation_derived", "canonical_protein_derived", "来自经典蛋白编码区且没有符合当前定义的基因突变", "wild-type protein、overexpressed protein、canonical protein"],
], widths=[3.5, 3.5, 6.2, 2.4], font_size=8.8)
add_body(doc, "本课题暂不把基因融合、RNA 编辑、异常剪接、病毒来源和蛋白酶体拼接等少见机制设置为正式主分类。若论文证据明确，应保留 original_origin_text 和机制描述；后续根据试点频率和人工复核结果决定是否新增分类。蛋白酶体拼接尤其需要保留候选或争议状态，不能仅凭算法识别结果视为已确认来源。", first_line=True)
add_heading(doc, "4.3 分类结论和证据状态", 2)
add_table(doc, ["字段", "含义"], [
    ["provisional_class", "Agent 根据当前证据提出的候选分类"],
    ["confirmed_class", "人工审核后进入正式数据集的分类"],
    ["classification_status", "pending、approved、rejected 或 unresolved"],
    ["classification_basis", "direct 表示原文明确；inferred 表示可验证推断"],
    ["classification_confidence", "分类本身的可信度，不等同于天然呈递或免疫功能强度"],
    ["classification_evidence_ids/locator/quote", "支持分类的证据条目、原文定位和摘录"],
], widths=[5.5, 10.0])

add_heading(doc, "五、研究内容与技术路线", 1)
add_heading(doc, "5.1 文献检索与研究筛选", 2)
add_body(doc, "用户输入肿瘤类型、抗原、肽来源、HLA、免疫肽组学或 TCR-pMHC 等检索条件后，Agent 调用 PubMed、Europe PMC 等来源建立可恢复的检索任务。每篇论文保存 PMID、DOI、标题、期刊、摘要、全文获取状态和搜索运行 ID。论文级初筛判断其是否包含明确肽序列、来源信息或 HLA 结合证据，筛选结果和排除理由单独保留。")
add_heading(doc, "5.2 全文证据获取和定位", 2)
add_body(doc, "优先获取开放全文、XML、PDF 或可处理文本。对于每一项候选分类和关键字段，保存 evidence_id、来源文件、章节、页码、图号、表号、补充材料编号、原文摘录和定位状态。只有摘要时可以保存候选记录，但应将证据等级和字段完整性降级；无法获得任何可定位原始证据的记录不进入正式数据集。")
add_heading(doc, "5.3 肽主记录和实验观察抽取", 2)
add_body(doc, "肽主记录描述稳定的肽实体及其来源；实验观察描述该肽在特定研究、样本、供体、克隆、HLA 和实验条件下的结果。同一肽对应不同 HLA、供体、样本、克隆或 assay 时，生成不同实验观察，而不是覆盖原记录。阳性、阴性、模糊和冲突结果均保留。")
add_table(doc, ["数据对象", "主要字段", "作用"], [
    ["peptide_record", "peptide_id、peptide_sequence、source_gene、source_protein、mutation_type、origin class", "描述肽的稳定实体和来源"],
    ["experimental_observation", "study、HLA、assay、readout、sample、donor、clone、result", "描述一次具体实验或数据观察"],
    ["evidence_item", "evidence_id、quote、locator、source_file、source_reference", "保存可复核的原始证据"],
    ["review/audit", "reviewer、status、reason、old value、new value、run_id", "记录人工确认、修改和发布过程"],
], widths=[4.0, 7.2, 4.3], font_size=9)
add_heading(doc, "5.4 呈递和免疫学证据分层", 2)
add_table(doc, ["证据级别", "示例", "可以支持的结论"], [
    ["E0", "计算预测", "预测可能结合 HLA，不能单独证明天然呈递"],
    ["E1", "论文表述或可验证来源推断", "支持候选来源和分类，需保留推断依据"],
    ["E2", "外源合成肽实验", "支持在指定体系中的肽反应或结合"],
    ["E3", "直接 HLA 结合或多聚体实验", "支持指定条件下的 HLA/TCR 结合现象"],
    ["E4", "免疫肽组学检测", "支持样本中检测到天然 HLA 结合肽"],
    ["E5", "天然肿瘤细胞呈递或多来源验证", "支持更接近生理条件的呈递与识别"],
], widths=[2.3, 6.0, 7.2], font_size=9)
add_body(doc, "正式数据集允许 E0 至 E5 的记录，但 presentation_evidence_level、natural_presentation_status 和 data_confidence_grade 必须独立保存。一个分类可以是 high confidence，而其天然呈递证据仍然是 E0 或 E2；不能用分类可信度替代呈递证据。")
add_heading(doc, "5.5 Agent 输出和人工审核", 2)
add_body(doc, "Agent 输出结构化 JSON，包括 peptide_records、experimental_observations、classification_suggestions、evidence_items、field_uncertainty、needs_human_review 和 agent_run_id。模型只能填写 provisional_class，不能直接填写 confirmed_class 或 approved 状态。人工审核者可以接受、修改、拒绝或标记 unresolved，并要求保留修改原因和审计记录。")
add_heading(doc, "5.6 数据质量和版本化发布", 2)
add_body(doc, "系统对肽序列格式、HLA 命名、证据 ID、原文定位、分类词表、重复关系和字段完整性进行检查。正式发布只包含已审核观察，候选和待审核记录仍保留在候选库和审计日志中。数据集采用版本化发布方式，首个试点版本可命名为 v0.1，后续根据人工复核结果修订分类定义、提示词和数据字典。")

add_heading(doc, "六、研究方法", 1)
add_heading(doc, "6.1 数据标准化", 2)
add_bullet(doc, "肽序列：统一大小写、去除非序列字符、保留原始序列和标准化序列，并记录异常字符。")
add_bullet(doc, "HLA：保留论文原始写法，同时保存标准化等位基因；无法确定到等位基因级别时不强行补全。")
add_bullet(doc, "变异：保存原文变异描述，同时尽可能记录 HGVS、变异位置、野生型肽和变异型肽。")
add_bullet(doc, "来源：保存 source_gene、source_protein、source_transcript 和 original_origin_text，避免只保留一个推断标签。")
add_bullet(doc, "实验：分别保存 assay_type、readout_name、readout_value、unit、threshold、pMHC_format、target_cell 和 controls。")
add_heading(doc, "6.2 Agent 设计", 2)
add_table(doc, ["模块", "输入", "输出"], [
    ["检索模块", "主题、肿瘤类型、HLA、抗原或来源关键词", "论文候选、搜索记录、来源链接"],
    ["全文模块", "PMID、DOI、开放全文或本地文件", "可处理文本、页码和章节定位"],
    ["抽取模块", "论文证据上下文", "肽记录、实验观察、字段候选"],
    ["分类模块", "来源描述、序列、变异、修饰和证据", "provisional_class、basis、confidence、rationale"],
    ["审核模块", "候选记录和证据条目", "approved、rejected、unresolved 及审计记录"],
    ["发布模块", "审核通过记录", "版本化正式数据集"],
], widths=[3.4, 6.2, 5.9], font_size=9)
add_heading(doc, "6.3 分类判定规则", 2)
add_body(doc, "分类首先依据论文是否明确描述来源。若原文直接写出点突变、移码、翻译后修饰、非编码区编码或经典蛋白编码区来源，记录为 direct。若原文未给出标准术语，但突变注释、阅读框变化、序列关系和基因组注释能够形成可复核链条，可以记录为 inferred。若不同证据指向不同分类，使用 unclassified 或 unresolved，并把冲突记录保存为独立审计信息。")
add_heading(doc, "6.4 人工复核设计", 2)
add_body(doc, "试点阶段由两名整理者对重叠论文或至少 20% 的候选记录进行独立复核。复核不只比较最终分类，还比较肽序列、来源基因、HLA、实验结果、证据定位和证据等级等字段。对分类结果使用一致率和 Cohen's kappa 或适合样本量的分类一致性统计；对证据定位进行逐项正确率评价。")

add_heading(doc, "七、评价指标与验收标准", 1)
add_table(doc, ["指标", "定义", "第一版目标"], [
    ["分类一致率", "Agent 候选分类与人工最终确认分类一致的记录比例", "≥90%"],
    ["证据定位正确率", "证据 ID、摘录和章节/页码/图表定位均正确的比例", "≥95%"],
    ["关键字段完整率", "肽序列、来源、HLA、证据和实验核心字段的完整比例", "试点后统计并持续提高"],
    ["冲突识别率", "被人工标记为冲突或不可判定的记录中，Agent 正确识别的比例", "建立基线并逐轮提高"],
    ["审核可追溯性", "候选、修改、确认、拒绝、发布均可由 run_id 和 audit_log 回溯", "100%"],
    ["未审核发布率", "未经人工审核的分类进入正式数据集的比例", "0"],
], widths=[4.1, 8.7, 2.7], font_size=9)
add_body(doc, "上述目标用于试点验收，不代表 Agent 可以替代人工判断。试点结束后，将根据错误类型修订分类定义、提示词、字段规则和证据要求。")

add_heading(doc, "八、可行性分析", 1)
add_heading(doc, "8.1 数据和文献基础", 2)
add_body(doc, "课题组已经形成 TCR-pMHC 数据字典、数据库建设计划、文献证据矩阵、筛选日志和观察记录模板，并完成了肽主记录、实验观察、证据条目和审计日志的基本数据结构设计。现有系统已能够支持论文候选、证据条目、候选观察、人工审核和正式发布之间的状态转换。")
add_heading(doc, "8.2 技术基础", 2)
add_body(doc, "系统采用 SQLite 保存结构化记录，以 Python 实现数据访问、候选生成、证据检查和审计流程，以 Agent runtime 连接检索、抽取和审核工具。软件已经实现四类来源分类、证据字段、人工分类审核和正式发布门禁；本开题方案将新增的经典蛋白编码区来源也纳入统一词表和提示词。")
add_heading(doc, "8.3 研究边界", 2)
add_body(doc, "第一版不试图解决所有抗原来源机制的统一理论问题，不把缺少原始证据的记录强行纳入高可信集合，也不把预测分数直接解释为天然呈递或免疫治疗效果。HLA-II 作为兼容扩展，主要评价仍围绕 HLA-I 和肿瘤抗原肽来源分类展开。")

add_heading(doc, "九、可能的创新点", 1)
for item in [
    "提出面向 HLA 结合肿瘤抗原肽的来源分类与证据分层联合框架，将来源机制、呈递状态、免疫学结果和数据真实性分别建模。",
    "以肽主记录和实验观察子记录组织数据，支持同一肽在不同 HLA、供体、克隆、样本和实验中的多上下文表示。",
    "将原文摘录、定位、判定依据、分类置信度和审计记录作为分类结论的组成部分，形成可复核的证据链。",
    "构建候选生成、人工确认和正式发布分离的 Agent 工作流，降低自动抽取错误直接进入正式数据集的风险。",
    "建立适用于预测、外源肽实验、HLA 结合、免疫肽组学和天然肿瘤细胞呈递的分层证据体系。",
]:
    add_bullet(doc, item)

add_heading(doc, "十、风险、局限与应对措施", 1)
add_table(doc, ["风险或局限", "可能影响", "应对措施"], [
    ["全文或补充材料无法获取", "来源和定位不完整", "保留筛选记录；不发布为高可信正式观察"],
    ["同一肽有多个来源解释", "分类冲突", "保留原始描述，使用 unclassified 或 unresolved，等待人工判断"],
    ["质谱鉴定存在假阳性", "天然呈递证据被高估", "保存 FDR、谱图支持、合成肽验证和证据等级"],
    ["HLA 命名不完整或不规范", "结合关系难以比较", "保留原始值并单独保存标准化值，不进行无依据补全"],
    ["Agent 过度推断", "分类准确性下降", "强制 evidence_id、locator、quote 和人工审核门禁"],
    ["试点样本偏向开放全文论文", "结果外推性不足", "报告论文来源偏倚，并在后续扩大来源范围"],
], widths=[4.2, 5.0, 6.3], font_size=9)

add_heading(doc, "十一、预期成果", 1)
add_bullet(doc, "形成肿瘤抗原肽来源分类和证据分层的数据字典 v0.1。")
add_bullet(doc, "完成 30 至 50 篇原始论文的试点整理，形成 100 至 300 个肽主记录及关联实验观察。")
add_bullet(doc, "实现肽来源候选分类、证据定位、人工审核、审计和版本化发布功能。")
add_bullet(doc, "形成分类一致率、证据定位正确率、字段完整率和冲突识别率评价结果。")
add_bullet(doc, "形成硕士学位论文、软件原型、结构化试点数据集和可复用的文献整理流程。")

add_heading(doc, "十二、研究进度安排", 1)
add_table(doc, ["阶段", "主要工作", "阶段成果"], [
    ["第 1 至 2 个月", "补充分子生物学、肿瘤免疫学、HLA 呈递和免疫肽组学知识；确定纳入和排除标准", "文献综述、分类定义、数据字典初稿"],
    ["第 3 至 4 个月", "完成核心数据库和论文资源比较；筛选试点论文", "资源比较表、筛选日志、试点论文清单"],
    ["第 5 至 7 个月", "完成论文全文获取、肽序列抽取、来源分类和证据定位", "候选数据集 v0.1、争议记录表"],
    ["第 8 至 9 个月", "开展双人复核和 Agent 提示词、分类规则迭代", "人工复核结果、错误分析、规则 v0.2"],
    ["第 10 个月", "完成正式审核、版本化发布和评价指标统计", "正式试点数据集、评价报告"],
    ["第 11 至 12 个月", "论文撰写、系统整理、答辩材料准备", "学位论文初稿、软件和数据说明"],
], widths=[3.4, 8.0, 4.1], font_size=9)

add_heading(doc, "十三、开题后需要进一步确认的事项", 1)
add_bullet(doc, "学院或导师是否有固定开题报告模板、章节顺序、字数和参考文献格式。")
add_bullet(doc, "HLA-II 在试点中是作为少量扩展样本，还是与 HLA-I 采用相同的论文纳入比例。")
add_bullet(doc, "canonical_protein_derived 是否只包括野生型或过表达肿瘤相关抗原，是否纳入其他经典蛋白编码区肽。")
add_bullet(doc, "预测和外源合成肽进入正式数据集时，导师认可的最低证据等级和数据置信度规则。")
add_bullet(doc, "研究成果更强调数据库与 Agent 工具，还是更强调四类来源肽的生物学比较。")

add_heading(doc, "参考文献", 1)
refs = [
    "Chong C, Müller M, Pak HS, et al. Integrated proteogenomic deep sequencing and analytics accurately identify non-canonical peptides in tumor immunopeptidomes. Nature Communications, 2020, 11:1293. DOI: 10.1038/s41467-020-14968-9.",
    "Chong C, Coukos G, Bassani-Sternberg M. Identification of tumor antigens with immunopeptidomics. Nature Biotechnology, 2022, 40:175-188. DOI: 10.1038/s41587-021-01038-8.",
    "Bagaev DV, et al. VDJdb in 2018: toward a universal T-cell receptor database. Nucleic Acids Research. DOI: 10.1093/nar/gkx760.",
    "Vita R, et al. The Immune Epitope Database and Analysis Resource in 2019. Nucleic Acids Research.",
    "Admon A. Are There Indeed Spliced Peptides in the Immunopeptidome? Molecular & Cellular Proteomics, 2021.",
    "Huang J, et al. Molecular mechanism of phosphopeptide neoantigen immunogenicity. Nature Communications, 2023, 14:3763. DOI: 10.1038/s41467-023-39425-1.",
    "AIRR Community. AIRR Standards: Receptor and Reactivity data representations. https://docs.airr-community.org/.",
    "郑州大学生物医学工程课题组. TCR-pMHC 数据库建设计划 v1.0. 内部工作文档.",
    "郑州大学生物医学工程课题组. TCR-pMHC 数据字典 v0.1. 内部工作文档.",
    "郑州大学生物医学工程课题组. TCR-pMHC 文献与证据矩阵 v0.1. 内部工作文档.",
]
for i, ref in enumerate(refs, 1):
    add_reference(doc, i, ref)

doc.core_properties.title = "肿瘤抗原肽来源分类与证据可追溯整理 Agent 的构建及初步验证"
doc.core_properties.subject = "郑州大学生物医学工程硕士学位论文开题报告初稿"
doc.core_properties.author = "[待填写]"
doc.core_properties.comments = "开题报告初稿，个人信息和学院格式待补充。"
doc.save(OUT)
print(OUT)
