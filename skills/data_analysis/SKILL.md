---
name: 数据分析与图表
description: 读取 CSV/Excel，清洗字段，计算统计指标并生成图表
kind: analysis
allowed_tools: [list_directory, read_file, read_spreadsheet, run_python_script, write_file, generate_report]
---

# 数据分析与图表

1. 先确认数据字段、行数、缺失值和编码。
2. 所有清洗步骤必须可复现，优先写成工作区脚本。
3. 统计结果要同时给出样本量和计算口径。
4. 图表必须标明坐标含义和数据来源。
5. 分析报告写入工作区 `reports/`。
