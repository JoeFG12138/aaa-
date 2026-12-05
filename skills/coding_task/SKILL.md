---
name: 工作区脚本任务
description: 在工作区内创建、修改、运行和测试脚本，并根据报错迭代
kind: coding
allowed_tools: [list_directory, read_file, write_file, apply_patch, run_python_script, run_tests, execute_command]
---

# 工作区脚本任务

1. 先查看工作区结构，再决定新建文件还是修改已有文件。
2. 所有脚本必须写在 `workspace/` 内，禁止写系统目录。
3. 修改已有文件优先使用 `apply_patch`，避免整文件覆盖。
4. 运行脚本前说明将要执行的命令和文件。
5. 出错时保留原始报错，逐步修复；不得伪造运行结果。
6. 完成后报告脚本路径、运行命令、关键输出和剩余问题。
