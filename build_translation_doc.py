from pathlib import Path
from docx import Document
from docx.shared import Pt, Cm
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

base = Path('.')
out = base / 'Tumor_antigens_full_Chinese_translation.docx'
text = (base / 'translated_paper.txt').read_text(encoding='utf-8')

doc = Document()
sec = doc.sections[0]
sec.top_margin = Cm(2.0)
sec.bottom_margin = Cm(2.0)
sec.left_margin = Cm(2.2)
sec.right_margin = Cm(2.2)

styles = doc.styles
styles['Normal'].font.name = 'Microsoft YaHei'
styles['Normal']._element.rPr.rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
styles['Normal'].font.size = Pt(10.5)
styles['Normal'].paragraph_format.line_spacing = 1.35
styles['Normal'].paragraph_format.space_after = Pt(5)
for name, size in [('Title', 18), ('Heading 1', 14), ('Heading 2', 12)]:
    styles[name].font.name = 'Microsoft YaHei'
    styles[name]._element.rPr.rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
    styles[name].font.size = Pt(size)
    styles[name].font.bold = True
    styles[name].font.color.rgb = None

paras = [p.strip() for p in text.split('\n\n') if p.strip()]
heading1 = {
    '摘要','引言','研究结果','讨论','方法','伦理声明','原发性人 NSCLC 和黑色素瘤样本',
    '黑色素瘤细胞系','RNA 提取与测序','鸟枪法质谱数据库构建','MHC I 相关肽免疫沉淀',
    '质谱分析','靶向质谱分析','生物信息学分析','定量和统计分析','数据可用性','代码可用性',
    '参考文献','致谢','作者贡献','利益冲突','补充信息与机构','开放获取许可','扩展数据图注'
}
heading2 = {'黑色素瘤和 NSCLC 中未突变 TA 的数量超过 mTSA','预测的 mTSA 是较差的 MAP 生成者',
            '预测的 mTSA 优先位于 MAP 热点之外','aeTSA 具有免疫原性，可能参与 ICB 反应',
            'aeTSA 是免疫治疗的理想候选物','与细胞状态相对应的 TA 表达'}

for i, p in enumerate(paras):
    if i == 0:
        para = doc.add_paragraph(style='Title')
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    elif p in heading1:
        para = doc.add_paragraph(style='Heading 1')
    elif p in heading2:
        para = doc.add_paragraph(style='Heading 2')
    elif p.startswith(('图 1 ','图 2 ','图 3 ','图 4 ','图 5 ','图 6 ','图 7 ','图 8 ', '扩展数据图')):
        para = doc.add_paragraph(style='Heading 2')
    else:
        para = doc.add_paragraph(style='Normal')
    para.add_run(p)

# Preserve the complete bibliographic records in their original citation form.
refs = []
for page in (16, 17, 18):
    refs.append((base / f'paper_pages/page_{page:02d}.txt').read_text(encoding='utf-8'))
refs_text = '\n'.join(refs)
start = refs_text.find('References')
end = refs_text.find('Acknowledgements')
if start >= 0:
    original_refs = refs_text[start:end if end > start else None]
    doc.add_paragraph('参考文献原文（保留作者、期刊和 DOI 以便检索）', style='Heading 1')
    for p in [x.strip() for x in original_refs.split('\n\n') if x.strip()]:
        if p.startswith('References'):
            continue
        doc.add_paragraph(p, style='Normal')

# Footer with page number field.
footer = sec.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
run = footer.add_run('中文译文 | 第 ')
fld = OxmlElement('w:fldSimple')
fld.set(qn('w:instr'), 'PAGE')
run._r.addnext(fld)
footer.add_run(' 页')

doc.core_properties.title = '黑色素瘤和非小细胞肺癌中的肿瘤抗原中文译文'
doc.core_properties.subject = 'Tumor antigens preferentially derive from unmutated genomic sequences in melanoma and non-small cell lung cancer'
doc.core_properties.author = 'OpenAI'
doc.save(out)
print(out)
