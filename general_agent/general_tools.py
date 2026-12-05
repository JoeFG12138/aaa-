"""General-purpose tools exposed to the Agent runtime."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import workspace


def _truncate(text: str, limit: int = 12000) -> str:
    value = str(text or "")
    return value if len(value) <= limit else value[:limit] + "\n[已截断]"


def web_search(query: str, limit: int = 5) -> dict[str, Any]:
    term = str(query or "").strip()
    if not term:
        raise ValueError("web_search 需要提供 query")
    try:
        import requests
        from bs4 import BeautifulSoup
    except ImportError as exc:
        return {"query": term, "results": [], "error": f"缺少依赖：{exc}"}
    try:
        response = requests.get(
            "https://html.duckduckgo.com/html/",
            params={"q": term},
            headers={"User-Agent": "Mozilla/5.0 TCR-pMHC Workbench"},
            timeout=15,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        results = []
        for node in soup.select(".result")[: max(1, min(int(limit or 5), 20))]:
            anchor = node.select_one("a.result__a")
            if anchor is None:
                continue
            snippet = node.select_one(".result__snippet")
            results.append({
                "title": anchor.get_text(" ", strip=True),
                "url": str(anchor.get("href") or ""),
                "snippet": snippet.get_text(" ", strip=True) if snippet else "",
            })
        return {"query": term, "results": results, "count": len(results)}
    except Exception as exc:
        return {"query": term, "results": [], "error": _truncate(exc)}


def web_fetch(url: str, max_chars: int = 20000) -> dict[str, Any]:
    target = str(url or "").strip()
    if not re.match(r"^https?://", target, re.IGNORECASE):
        raise ValueError("web_fetch 只接受 http/https URL")
    try:
        import requests
        from bs4 import BeautifulSoup
    except ImportError as exc:
        return {"url": target, "error": f"缺少依赖：{exc}"}
    try:
        response = requests.get(
            target,
            headers={"User-Agent": "Mozilla/5.0 TCR-pMHC Workbench"},
            timeout=20,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        for node in soup(["script", "style", "noscript"]):
            node.decompose()
        text = soup.get_text("\n", strip=True)
        return {
            "url": target,
            "final_url": str(response.url),
            "title": soup.title.get_text(strip=True) if soup.title else "",
            "text": _truncate(text, int(max_chars or 20000)),
        }
    except Exception as exc:
        return {"url": target, "error": _truncate(exc)}


def read_spreadsheet(path: str, sheet: str = "", max_rows: int = 200, max_cols: int = 40) -> dict[str, Any]:
    target = workspace.safe_path(path, must_exist=True)
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        return {"path": workspace.relative_path(target), "error": f"缺少 openpyxl：{exc}"}
    workbook = load_workbook(target, read_only=True, data_only=True)
    name = str(sheet or "").strip() or workbook.sheetnames[0]
    if name not in workbook.sheetnames:
        raise ValueError(f"工作表不存在：{name}；可用：{workbook.sheetnames}")
    ws = workbook[name]
    rows = []
    for row in ws.iter_rows(
        min_row=1,
        max_row=max(1, min(int(max_rows or 200), 5000)),
        max_col=max(1, min(int(max_cols or 40), 200)),
        values_only=True,
    ):
        rows.append(["" if value is None else value for value in row])
    workbook.close()
    return {
        "path": workspace.relative_path(target),
        "sheet": name,
        "sheets": workbook.sheetnames,
        "rows": rows,
        "row_count": len(rows),
    }


def read_docx(path: str, max_chars: int = 20000) -> dict[str, Any]:
    target = workspace.safe_path(path, must_exist=True)
    try:
        from docx import Document
    except ImportError as exc:
        return {"path": workspace.relative_path(target), "error": f"缺少 python-docx：{exc}"}
    document = Document(str(target))
    paragraphs = [item.text.strip() for item in document.paragraphs if item.text.strip()]
    tables = []
    for table in document.tables[:20]:
        tables.append([[cell.text.strip() for cell in row.cells] for row in table.rows[:50]])
    return {
        "path": workspace.relative_path(target),
        "paragraphs": paragraphs,
        "tables": tables,
        "text": _truncate("\n".join(paragraphs), int(max_chars or 20000)),
    }


def generate_report(title: str, sections: list[dict[str, Any]], path: str = "", format: str = "md") -> dict[str, Any]:
    name = str(title or "Agent 报告").strip()
    parts = [f"# {name}", ""]
    for index, section in enumerate(sections if isinstance(sections, list) else [], start=1):
        heading = str((section or {}).get("heading") or f"第 {index} 部分").strip()
        body = str((section or {}).get("body") or "").strip()
        parts.extend([f"## {heading}", "", body, ""])
    content = "\n".join(parts).strip() + "\n"
    suffix = ".docx" if str(format or "md").lower() in {"docx", "word"} else ".md"
    default_name = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", name)[:80] or "report"
    target_path = path or f"reports/{default_name}{suffix}"
    target = workspace.write_file(target_path, content)
    if suffix == ".docx":
        try:
            from docx import Document
            document = Document()
            document.add_heading(name, 0)
            for index, section in enumerate(sections if isinstance(sections, list) else [], start=1):
                document.add_heading(str((section or {}).get("heading") or f"第 {index} 部分"), level=1)
                document.add_paragraph(str((section or {}).get("body") or ""))
            doc_target = workspace.safe_path(target_path).with_suffix(".docx")
            doc_target.parent.mkdir(parents=True, exist_ok=True)
            document.save(str(doc_target))
            workspace.record_artifact(doc_target, "report", {"title": name, "format": "docx"})
            target = {"path": workspace.relative_path(doc_target), "action": "written"}
        except Exception as exc:
            target["docx_error"] = _truncate(exc)
    workspace.record_artifact(target["path"], "report", {"title": name, "format": suffix.lstrip(".")})
    return target


def _artifact_path(path: str, default_name: str, suffix: str) -> Path:
    """Resolve an output path inside the workspace and create its parent."""
    name = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", default_name)[:80].strip("_") or "agent_output"
    raw = str(path or "").strip() or f"reports/{name}{suffix}"
    target = workspace.safe_path(raw)
    if target.suffix.lower() != suffix:
        target = target.with_suffix(suffix)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _json_argument(value: Any) -> Any:
    """Accept already-decoded JSON or a JSON string from a model tool call."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            return json.loads(text)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"参数不是合法 JSON：{exc}") from exc
    return value


def export_xlsx(path: str = "", sheets: Any = None, title: str = "数据导出") -> dict[str, Any]:
    """Write one or more sheets to an xlsx file in the workspace.

    ``sheets`` is a list of ``{"name": ..., "rows": [[...], ...]}`` objects.
    The first row of each sheet is treated as the header: frozen, bold and
    filterable.  Values are written as-is so numeric columns stay numeric.
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        return {"error": f"缺少 openpyxl：{exc}"}
    parsed = _json_argument(sheets)
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("export_xlsx 需要提供非空 sheets 列表")
    target = _artifact_path(path, str(title or "数据导出"), ".xlsx")
    workbook = Workbook()
    workbook.remove(workbook.active)
    summary = []
    for index, raw_sheet in enumerate(parsed[:50], start=1):
        sheet_data = raw_sheet if isinstance(raw_sheet, dict) else {"rows": raw_sheet}
        rows = _json_argument(sheet_data.get("rows") or [])
        if not isinstance(rows, list):
            raise ValueError(f"第 {index} 个工作表的 rows 必须是二维数组")
        sheet_name = str(sheet_data.get("name") or f"Sheet{index}")[:31]
        sheet = workbook.create_sheet(sheet_name)
        written = 0
        for row_index, row in enumerate(rows[:20000], start=1):
            values = row if isinstance(row, (list, tuple)) else [row]
            for col_index, value in enumerate(values[:200], start=1):
                sheet.cell(row=row_index, column=col_index, value=value)
            written += 1
        if written:
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = (
                f"A1:{get_column_letter(max(1, min(len(rows[0]) if isinstance(rows[0], (list, tuple)) else 1, 200)))}{written}"
            )
            for cell in sheet[1]:
                cell.font = Font(bold=True)
                cell.alignment = Alignment(vertical="center")
            for column in sheet.columns:
                width = max((len(str(cell.value or "")) for cell in column[:200]), default=8)
                sheet.column_dimensions[get_column_letter(column[0].column)].width = min(max(width + 2, 10), 48)
        summary.append({"name": sheet_name, "rows": written})
    workbook.save(str(target))
    workspace.record_artifact(target, "xlsx", {"title": title, "sheets": summary})
    return {
        "path": workspace.relative_path(target),
        "sheets": summary,
        "size": target.stat().st_size,
        "action": "written",
    }


def _cjk_font_name() -> str:
    """Pick an installed font that can render Chinese in PDF/chart output."""
    try:
        from matplotlib import font_manager
        available = {item.name for item in font_manager.fontManager.ttflist}
        for candidate in ("Microsoft YaHei", "SimHei", "SimSun", "DengXian", "KaiTi", "Noto Sans CJK SC"):
            if candidate in available:
                return candidate
    except Exception:
        pass
    return "DejaVu Sans"


def render_chart(path: str = "", chart_type: str = "bar", title: str = "",
                 labels: Any = None, series: Any = None, x_label: str = "",
                 y_label: str = "", format: str = "png", width: int = 10,
                 height: int = 6) -> dict[str, Any]:
    """Render a small chart to png/svg/pdf in the workspace.

    ``series`` is a list of ``{"name": ..., "values": [...]}``.  Chinese text
    uses an installed CJK font when available, so labels are not tofu blocks.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        return {"error": f"缺少 matplotlib：{exc}"}
    label_values = _json_argument(labels)
    series_values = _json_argument(series)
    if not isinstance(label_values, list) or not isinstance(series_values, list) or not series_values:
        raise ValueError("render_chart 需要 labels 数组和非空 series 数组")
    kind = str(chart_type or "bar").strip().lower()
    if kind not in {"bar", "barh", "line", "pie", "scatter", "area"}:
        raise ValueError(f"不支持的图表类型：{kind}")
    suffix = ".pdf" if str(format or "png").lower() == "pdf" else (
        ".svg" if str(format or "png").lower() == "svg" else ".png"
    )
    target = _artifact_path(path, str(title or "chart"), suffix)
    name = _cjk_font_name()
    plt.rcParams["font.sans-serif"] = [name]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axes = plt.subplots(figsize=(max(4, min(int(width or 10), 24)), max(3, min(int(height or 6), 18))))
    x_positions = list(range(len(label_values)))
    plotted = []
    for item in series_values:
        entry = item if isinstance(item, dict) else {"values": item}
        values = list(_json_argument(entry.get("values") or []) or [])
        if kind == "pie":
            plotted.append((str(entry.get("name") or ""), values))
            continue
        numeric = []
        for value in values:
            try:
                numeric.append(float(value))
            except (TypeError, ValueError):
                numeric.append(0.0)
        label = str(entry.get("name") or "series")
        if kind == "line":
            axes.plot(x_positions, numeric, marker="o", label=label)
        elif kind == "barh":
            axes.barh(x_positions, numeric, label=label)
        elif kind == "scatter":
            axes.scatter(x_positions, numeric, label=label)
        elif kind == "area":
            axes.fill_between(x_positions, numeric, label=label, alpha=0.5)
        else:
            width_bar = 0.8 / max(1, len(series_values))
            offset = (plotted.__len__() - (len(series_values) - 1) / 2) * width_bar
            axes.bar([pos + offset for pos in x_positions], numeric, width=width_bar, label=label)
        plotted.append((label, numeric))
    if kind == "pie":
        pie_values = plotted[0][1] if plotted else []
        axes.pie(
            [float(value or 0) for value in pie_values],
            labels=[str(item) for item in label_values],
            autopct="%1.1f%%",
        )
        axes.axis("equal")
    else:
        axes.set_xticks(x_positions)
        axes.set_xticklabels([str(item) for item in label_values], rotation=0 if len(label_values) < 9 else 30, ha="right")
        if x_label:
            axes.set_xlabel(str(x_label))
        if y_label:
            axes.set_ylabel(str(y_label))
        if len(series_values) > 1 or any(str(item.get("name") or "") for item in series_values if isinstance(item, dict)):
            axes.legend()
        axes.grid(axis="y", alpha=0.25)
    if title:
        axes.set_title(str(title))
    figure.tight_layout()
    figure.savefig(str(target), dpi=160)
    plt.close(figure)
    workspace.record_artifact(target, "chart", {"title": title, "chart_type": kind, "series": len(series_values)})
    return {
        "path": workspace.relative_path(target),
        "chart_type": kind,
        "size": target.stat().st_size,
        "action": "written",
    }


def _wrap_text(text: str, width: int) -> list[str]:
    """Wrap mixed CJK/Latin text by display width, preserving newlines."""
    lines: list[str] = []
    for paragraph in str(text or "").splitlines() or [""]:
        current = ""
        used = 0
        for char in paragraph:
            step = 2 if ord(char) > 0x2E80 else 1
            if used + step > width and current:
                lines.append(current)
                current = ""
                used = 0
            current += char
            used += step
        lines.append(current)
    return lines


def export_pdf(path: str = "", title: str = "分析报告", sections: Any = None,
               subtitle: str = "") -> dict[str, Any]:
    """Render a text report to PDF using matplotlib's PDF backend.

    This avoids adding a new runtime dependency to the packaged workbench and
    still embeds Chinese text with an installed CJK font.  Sections are
    ``{"heading": ..., "body": ...}`` objects; a body may also be a list of
    lines, which is useful for tables exported as aligned text.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        matplotlib.rcParams["font.sans-serif"] = [_cjk_font_name()]
        matplotlib.rcParams["axes.unicode_minus"] = False
        from matplotlib.backends.backend_pdf import PdfPages
        from matplotlib.figure import Figure
        from matplotlib.font_manager import FontProperties
    except ImportError as exc:
        return {"error": f"缺少 matplotlib：{exc}"}
    parsed = _json_argument(sections)
    if not isinstance(parsed, list):
        raise ValueError("export_pdf 的 sections 必须是数组")
    target = _artifact_path(path, str(title or "分析报告"), ".pdf")
    # Use a family name rather than an absolute font file: the PDF backend
    # silently drops text drawn with FontProperties(fname=...) on Windows.
    font = FontProperties(family=_cjk_font_name())
    bold = FontProperties(family=_cjk_font_name(), weight="bold")
    pages_written = 0
    with PdfPages(str(target)) as pdf:
        figure = Figure(figsize=(8.27, 11.69))
        canvas_pdf = None
        # FigureCanvasAgg is required before text measurement in headless mode.
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        canvas_pdf = FigureCanvasAgg(figure)
        del canvas_pdf
        # Figure.text coordinates are normalised 0..1, not inches.
        y = 0.95
        fig_w_inches = 8.27

        def new_page():
            nonlocal figure, y, pages_written
            pdf.savefig(figure)
            pages_written += 1
            figure = Figure(figsize=(8.27, 11.69))
            FigureCanvasAgg(figure)
            y = 0.95

        def draw(text: str, prop, size: float, x: float = 0.09, gap: float = 0.022, color: str = "#1f2937"):
            nonlocal y
            font_copy = prop.copy()
            font_copy.set_size(size)
            available_inches = fig_w_inches * (1 - x - 0.08)
            wrapped = _wrap_text(text, max(20, int(available_inches * 100 / size * 0.9)))
            for line in wrapped:
                if y < 0.07:
                    new_page()
                figure.text(x, y, line, fontproperties=font_copy, color=color, va="top")
                y -= gap

        title_font = bold.copy()
        title_font.set_size(19)
        figure.text(0.09, y, str(title or "分析报告"), fontproperties=title_font, va="top")
        y -= 0.055
        if subtitle:
            draw(str(subtitle), font, 10.5, gap=0.021, color="#4b5563")
            y -= 0.02
        for index, raw_section in enumerate(parsed, start=1):
            section = raw_section if isinstance(raw_section, dict) else {"body": raw_section}
            heading = str(section.get("heading") or f"第 {index} 部分")
            if y < 0.12:
                new_page()
            draw(heading, bold, 13.5, gap=0.028, color="#0f3d68")
            body = section.get("body") or ""
            body_lines = body if isinstance(body, list) else [body]
            for line in body_lines:
                draw(str(line), font, 10.5, x=0.11, gap=0.022)
            y -= 0.025
        pdf.savefig(figure)
        pages_written += 1
    workspace.record_artifact(target, "pdf", {"title": title, "pages": pages_written})
    return {
        "path": workspace.relative_path(target),
        "pages": pages_written,
        "size": target.stat().st_size,
        "action": "written",
    }


def _python_executable() -> str:
    override = os.getenv("TCR_PMHC_PYTHON", "").strip()
    return override or sys.executable


def _run_command(argv: list[str], timeout: int = 120) -> dict[str, Any]:
    python = _python_executable()
    command = [python if item == "@PYTHON@" else str(item) for item in argv]
    from . import sandbox
    result = sandbox.run_command(
        command,
        cwd=workspace.ensure_workspace(),
        timeout=max(1, min(int(timeout or 120), 600)),
    )
    result["command"] = command
    result["stdout"] = _truncate(result.get("stdout", ""))
    result["stderr"] = _truncate(result.get("stderr", ""))
    result["cwd"] = workspace.relative_path(workspace.ensure_workspace())
    return result


def run_python_script(path: str, args: list[str] | None = None, timeout: int = 120) -> dict[str, Any]:
    target = workspace.safe_path(path, must_exist=True)
    if target.suffix.lower() != ".py":
        raise ValueError("run_python_script 只能运行 .py 文件")
    result = _run_command(["@PYTHON@", str(target)] + [str(item) for item in (args or [])], timeout)
    result["path"] = workspace.relative_path(target)
    workspace.record_artifact(target, "script_run", {"returncode": result["returncode"]})
    return result


def run_tests(path: str = "", timeout: int = 180) -> dict[str, Any]:
    target = workspace.safe_path(path) if str(path or "").strip() else workspace.ensure_workspace()
    argv = ["@PYTHON@", "-m", "pytest", "-q"]
    if target != workspace.ensure_workspace():
        argv.append(str(target))
    result = _run_command(argv, timeout)
    result["target"] = workspace.relative_path(target)
    return result


def execute_command(argv: list[str], timeout: int = 120) -> dict[str, Any]:
    """Run only an allow-listed, shell-free command inside the workspace."""
    values = [str(item) for item in (argv or [])]
    if not values:
        raise ValueError("execute_command 需要提供 argv")
    allowed_prefixes = {
        "@PYTHON@": 1,
        "python": 1,
        "py": 1,
        "pytest": 1,
        "git": 2,
    }
    head = values[0]
    if head not in allowed_prefixes:
        raise PermissionError(f"命令不在白名单中：{head}")
    if head == "git":
        subcommand = values[1] if len(values) > 1 else ""
        if subcommand not in {"status", "diff", "log", "show"}:
            raise PermissionError(f"git 子命令不在白名单中：{subcommand}")
    result = _run_command(values, timeout)
    workspace.record_artifact(workspace.ensure_workspace(), "command_run", {"command": result["command"]})
    return result
