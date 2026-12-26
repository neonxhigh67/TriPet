"""Daily & weekly work reports and sanitized Markdown / CSV / PNG exporters."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen

from tripet.core.companion import short_tokens

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,}|AIza[0-9A-Za-z\-_]{16,}|Bearer\s+[A-Za-z0-9._\-]{8,})",
    re.IGNORECASE,
)
_ABS_WIN_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'|<>]+")
_ABS_POSIX_RE = re.compile(r"(?:^|(?<=\s))/(?:Users|home|var|etc|opt|tmp)/[^\s\"'|<>]+")


def sanitize_text(text: str) -> str:
    """Redact API keys and absolute local paths before exporting."""
    clean = _SECRET_RE.sub("[REDACTED]", str(text or ""))
    clean = _ABS_WIN_RE.sub(lambda m: Path(m.group(0)).name or "project", clean)
    clean = _ABS_POSIX_RE.sub(lambda m: Path(m.group(0)).name or "project", clean)
    return clean


def sanitize_project(path: str) -> str:
    raw = str(path or "").strip()
    if not raw or raw in {"未归类", "未知"}:
        return "未归类"
    name = Path(raw).name
    return sanitize_text(name or "未归类")


def sanitize_session(sid: str) -> str:
    raw = str(sid or "").strip()
    if not raw:
        return "未知"
    return sanitize_text(raw[:8])


def sanitize_csv_cell(value: str) -> str:
    text = sanitize_text(value)
    if text.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def week_range(anchor: date | None = None) -> tuple[date, date]:
    day = anchor or date.today()
    monday = day - timedelta(days=day.weekday())
    sunday = min(date.today(), monday + timedelta(days=6))
    return monday, sunday


@dataclass
class WorkReport:
    kind: str  # "daily" | "weekly" | "range"
    start: str
    end: str
    platform: str
    exchange: float
    report: object
    spend_reports: list = field(default_factory=list)
    journal_lines: list[str] = field(default_factory=list)

    @property
    def title(self) -> str:
        plat = {"all": "全部平台", "Codex": "Codex", "Antigravity": "Antigravity"}.get(
            self.platform, self.platform
        )
        if self.kind == "daily" or self.start == self.end:
            return f"TriPet 工作日报 · {plat} · {self.end}"
        if self.kind == "weekly":
            return f"TriPet 工作周报 · {plat} · {self.start} 至 {self.end}"
        return f"TriPet 用量报告 · {plat} · {self.start} 至 {self.end}"

    def to_markdown(self) -> str:
        r = self.report
        a = r.total
        hit = f"{a.cache_hit_rate:.1%}" if a.cache_hit_rate is not None else "—"
        lines = [
            f"# {self.title}",
            "",
            "> 本报告已默认脱敏：不包含 API Key、对话正文与本地绝对路径。费用按事件当日价格与汇率估算，以实际账单为准。",
            "",
            "## 总览",
            "",
            "| 指标 | 数值 |",
            "| --- | ---: |",
            f"| 总 Token | {a.total:,} |",
            f"| 输入 Token（含缓存读取 / 写入） | {a.inp:,}（{a.cached:,} / {a.writes:,}） |",
            f"| 缓存命中率 | {hit} |",
            f"| 输出 Token（含推理） | {a.out:,}（{a.reasoning:,}） |",
            f"| 估算费用 | {a.cost(self.exchange)} |",
            f"| 活跃会话 / 项目数 | {len(a.sessions)} / {len(r.projects)} |",
        ]
        if a.unknown:
            lines.append(f"| 未定价 Token（金额不完整） | {a.unknown:,} |")
        if r.platforms:
            lines.extend(["", "## 平台占比", "", "| 平台 | Token | 占比 | 估算费用 |", "| --- | ---: | ---: | ---: |"])
            for plat, stats in sorted(r.platforms.items(), key=lambda x: -x[1].total):
                share = f"{stats.total / a.total:.1%}" if a.total else "0%"
                lines.append(f"| {plat} | {stats.total:,} | {share} | {stats.cost(self.exchange)} |")
        if r.projects:
            lines.extend(
                ["", "## 项目成本排行", "", "| 项目 | Token | 缓存命中率 | 估算费用 |", "| --- | ---: | ---: | ---: |"]
            )
            for proj, stats in sorted(r.projects.items(), key=lambda x: (-x[1].usd, -x[1].total)):
                phit = f"{stats.cache_hit_rate:.1%}" if stats.cache_hit_rate is not None else "—"
                lines.append(
                    f"| {sanitize_project(proj)} | {stats.total:,} | {phit} | {stats.cost(self.exchange)} |"
                )
        if r.models:
            lines.extend(
                ["", "## 模型占比", "", "| 模型 | Token | 占比 | 估算费用 |", "| --- | ---: | ---: | ---: |"]
            )
            for model, stats in sorted(r.models.items(), key=lambda x: -x[1].total):
                share = f"{stats.total / a.total:.1%}" if a.total else "0%"
                lines.append(
                    f"| {sanitize_text(model)} | {stats.total:,} | {share} | {stats.cost(self.exchange)} |"
                )
        if len(r.days) > 1:
            lines.extend(["", "## 每日明细", "", "| 日期 | Token | 缓存命中率 | 估算费用 |", "| --- | ---: | ---: | ---: |"])
            for day in sorted(r.days):
                stats = r.days[day]
                dhit = f"{stats.cache_hit_rate:.1%}" if stats.cache_hit_rate is not None else "—"
                lines.append(f"| {day} | {stats.total:,} | {dhit} | {stats.cost(self.exchange)} |")
        if self.spend_reports:
            lines.extend(
                [
                    "",
                    "## DeepSeek 余额与消费估算（按币种隔离）",
                    "",
                    "| 币种 | 充值余额消耗估算 | 充值增加 | 赠金增加 | 赠金减少/过期 | 异常跳变 | 当前余额 |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for sp in self.spend_reports:
                bal = sp.money(sp.latest) if sp.latest is not None else "—"
                lines.append(
                    f"| {sp.currency} | {sp.money(sp.total_spend)} | {sp.money(sp.paid_topup)} "
                    f"| {sp.money(sp.gift_grant)} | {sp.money(sp.gift_other)} | {sp.money(sp.anomaly)} | {bal} |"
                )
        if self.journal_lines:
            lines.extend(["", "## 陪伴手账", ""])
            for item in self.journal_lines:
                lines.append(f"- {sanitize_text(item)}")
        return sanitize_text("\n".join(lines)) + "\n"

    def to_text(self) -> str:
        text = self.report.summary(self.exchange)
        if self.spend_reports:
            parts = ["", "DeepSeek 消费估算（按币种隔离）"]
            for sp in self.spend_reports:
                parts.append(
                    f"• {sp.currency}：消耗 {sp.money(sp.total_spend)} · 充值 +{sp.money(sp.paid_topup)} "
                    f"· 赠金 +{sp.money(sp.gift_grant)} / -{sp.money(sp.gift_other)} · 异常跳变 {sp.money(sp.anomaly)}"
                )
            text += "\n" + "\n".join(parts)
        if self.journal_lines:
            text += "\n\n陪伴手账\n" + "\n".join(f"• {line}" for line in self.journal_lines)
        return sanitize_text(text)


def build_work_report(
    usage_index,
    start: date | str,
    end: date | str,
    *,
    kind: str = "daily",
    platform: str = "all",
    exchange: float = 0.0,
    journal=None,
) -> WorkReport:
    rep = usage_index.report(start, end, platform, exchange=exchange)
    spends = []
    if platform in ("all", "DeepSeek"):
        curs = usage_index.deepseek_currencies()
        for cur in curs:
            sp = usage_index.deepseek_spend(start, end, cur)
            if sp.samples or sp.latest is not None:
                spends.append(sp)
    jlines: list[str] = []
    if journal is not None and journal.enabled:
        s_d = start if isinstance(start, date) else date.fromisoformat(str(start))
        e_d = end if isinstance(end, date) else date.fromisoformat(str(end))
        cur_d = s_d
        while cur_d <= e_d:
            for entry in journal.daily_rows(cur_d):
                jlines.append(
                    f"{entry.day} {entry.role}：陪伴 {entry.duration_text} · {entry.turns} 轮 · {entry.interactions} 次互动"
                )
            cur_d += timedelta(days=1)
    return WorkReport(
        kind=kind,
        start=str(start),
        end=str(end),
        platform=platform,
        exchange=exchange,
        report=rep,
        spend_reports=spends,
        journal_lines=jlines,
    )


def export_markdown(work_report: WorkReport, path: str | Path) -> Path:
    target = Path(path)
    target.write_text(work_report.to_markdown(), encoding="utf-8")
    return target


def _trend(report):
    if report.start == report.end:
        return "24 小时用量分布", [report.hours[f"{hr:02d}"].total for hr in range(24)]
    day, end = date.fromisoformat(str(report.start)), date.fromisoformat(str(report.end))
    values = []
    while day <= end:
        value = report.days.get(day.isoformat())
        values.append(value.total if value else 0)
        day += timedelta(days=1)
    return "每日用量趋势", values


def render_report_png(
    work_report: WorkReport,
    path: str | Path,
    *,
    accent: str = "#6454d6",
    dark: bool = False,
) -> Path:
    """Render a sanitized 2x high-DPI summary card PNG using Qt QPainter (no matplotlib required)."""
    if QGuiApplication.instance() is None:
        raise RuntimeError("渲染 PNG 报告需要先初始化 Qt 应用实例")
    r = work_report.report
    a = r.total
    top_projects = sorted(r.projects.items(), key=lambda x: (-x[1].usd, -x[1].total))[:5]
    top_models = sorted(r.models.items(), key=lambda x: -x[1].total)[:5]
    spends = work_report.spend_reports[:2]

    w = 760
    # Use the same heading, row and section spacing as the drawing cursor below.
    h = 252 + 54
    for entries, row_h in ((top_projects, 26), (top_models, 24), (spends, 26)):
        if entries:
            h += 24 + row_h * len(entries) + 6
    scale = 2
    img = QImage(w * scale, h * scale, QImage.Format.Format_ARGB32)
    img.setDevicePixelRatio(scale)

    bg = QColor("#181a26" if dark else "#f7f8fc")
    card_bg = QColor("#232638" if dark else "#ffffff")
    border = QColor("#363a52" if dark else "#e2e6f0")
    ink = QColor("#f0f2fb" if dark else "#23253a")
    muted = QColor("#a1aac2" if dark else "#666d85")
    acc = QColor(accent)
    img.fill(bg)

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    def font(size: int, bold: bool = False) -> QFont:
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(size)
        f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return f

    # Outer card
    p.setBrush(card_bg)
    p.setPen(QPen(border, 1))
    p.drawRoundedRect(QRectF(18, 18, w - 36, h - 36), 18, 18)

    y = 38
    p.setFont(font(19, True))
    p.setPen(ink)
    p.drawText(QRectF(38, y, w - 76, 30), Qt.AlignmentFlag.AlignLeft, work_report.title)
    y += 34

    # KPI row
    hit = f"{a.cache_hit_rate:.1%}" if a.cache_hit_rate is not None else "—"
    kpis = [
        ("总 Token", f"{short_tokens(a.total)} ({a.total:,})"),
        ("API 估算费用", a.cost(work_report.exchange)),
        ("缓存命中率", hit),
        ("会话 / 项目", f"{len(a.sessions)} / {len(r.projects)}"),
    ]
    box_w = (w - 76 - 30) / 4
    for idx, (k_label, k_val) in enumerate(kpis):
        bx = 38 + idx * (box_w + 10)
        p.setBrush(QColor("#2c3047" if dark else "#f3f5fb"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(bx, y, box_w, 60), 10, 10)
        p.setFont(font(11))
        p.setPen(muted)
        p.drawText(QRectF(bx + 10, y + 8, box_w - 20, 18), Qt.AlignmentFlag.AlignLeft, k_label)
        p.setFont(font(15, True))
        p.setPen(acc if idx == 1 else ink)
        p.drawText(QRectF(bx + 10, y + 30, box_w - 20, 24), Qt.AlignmentFlag.AlignLeft, k_val)
    y += 78

    # Mini trend bars (daily if multi-day else hourly)
    trend_title, values = _trend(r)
    p.setFont(font(12, True))
    p.setPen(ink)
    p.drawText(QRectF(38, y, w - 76, 20), Qt.AlignmentFlag.AlignLeft, trend_title)
    y += 24
    chart_h = 68
    chart_w = w - 76
    peak = max(values, default=0) or 1
    step = chart_w / max(1, len(values))
    for idx, total in enumerate(values):
        bh = max(3.0, (chart_h - 14) * total / peak)
        bw = min(step * 0.68, 20.0)
        cx = 38 + (idx + 0.5) * step
        c = QColor(acc)
        if total == 0:
            c = QColor(border)
        elif total < peak:
            c.setAlpha(155)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(cx - bw / 2, y + chart_h - 14 - bh, bw, bh), 3, 3)
    y += chart_h + 10

    if top_projects:
        p.setFont(font(13, True))
        p.setPen(ink)
        p.drawText(QRectF(38, y, w - 76, 22), Qt.AlignmentFlag.AlignLeft, "项目成本排行（脱敏目录名）")
        y += 24
        for proj, stats in top_projects:
            p.setFont(font(12))
            p.setPen(ink)
            p.drawText(QRectF(38, y, 280, 22), Qt.AlignmentFlag.AlignLeft, sanitize_project(proj))
            p.setPen(muted)
            p.drawText(
                QRectF(330, y, 180, 22),
                Qt.AlignmentFlag.AlignRight,
                f"{short_tokens(stats.total)} Token",
            )
            p.setPen(acc)
            p.drawText(
                QRectF(520, y, w - 558, 22),
                Qt.AlignmentFlag.AlignRight,
                stats.cost(work_report.exchange),
            )
            y += 26
        y += 6

    if top_models:
        p.setFont(font(13, True))
        p.setPen(ink)
        p.drawText(QRectF(38, y, w - 76, 22), Qt.AlignmentFlag.AlignLeft, "模型占比")
        y += 24
        for model, stats in top_models:
            share = f"{stats.total / a.total:.1%}" if a.total else "0%"
            p.setFont(font(12))
            p.setPen(ink)
            p.drawText(QRectF(38, y, 280, 22), Qt.AlignmentFlag.AlignLeft, sanitize_text(model))
            p.setPen(muted)
            p.drawText(
                QRectF(330, y, 180, 22),
                Qt.AlignmentFlag.AlignRight,
                f"{short_tokens(stats.total)} ({share})",
            )
            p.setPen(acc)
            p.drawText(
                QRectF(520, y, w - 558, 22),
                Qt.AlignmentFlag.AlignRight,
                stats.cost(work_report.exchange),
            )
            y += 24
        y += 6

    if spends:
        p.setFont(font(13, True))
        p.setPen(ink)
        p.drawText(QRectF(38, y, w - 76, 22), Qt.AlignmentFlag.AlignLeft, "DeepSeek 余额消费估算")
        y += 24
        for sp in spends:
            p.setFont(font(12))
            p.setPen(muted)
            p.drawText(
                QRectF(38, y, w - 76, 22),
                Qt.AlignmentFlag.AlignLeft,
                f"{sp.currency}：消耗 {sp.money(sp.total_spend)} · 充值 +{sp.money(sp.paid_topup)} "
                f"· 赠金 +{sp.money(sp.gift_grant)} / -{sp.money(sp.gift_other)} · 异常跳变 {sp.money(sp.anomaly)}",
            )
            y += 26

    p.setFont(font(10))
    p.setPen(muted)
    note = "已脱敏：不含密钥、对话正文与本地绝对路径 · 估算费用仅供参考，以账单为准"
    if a.unknown:
        note = f"* 含 {short_tokens(a.unknown)} 未定价 Token（金额不完整） · " + note
    p.drawText(QRectF(38, h - 42, w - 76, 20), Qt.AlignmentFlag.AlignLeft, note)
    p.end()

    target = Path(path)
    if not img.save(str(target), "PNG"):
        raise OSError(f"无法保存 PNG 图片：{target}")
    return target
