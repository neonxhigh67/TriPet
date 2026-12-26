import calendar
from datetime import date, timedelta
from decimal import Decimal

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tripet.core.companion import deepseek_discount
from tripet.core.pricing import fetch_online_usd_cny
from tripet.core.reports import (
    build_work_report,
    export_markdown,
    render_report_png,
    sanitize_project,
    week_range,
)
from tripet.storage.usage import Totals, export_csv

from .style import COLORS, NumberBox, button, card, label, row, theme_style

MUTED = "#70768c"
OK = "#197a5e"
WARN = "#ae5425"
ERR = "#ac5037"


class SplitBar(QWidget):
    def __init__(self, left_val, right_val, left_color, right_color):
        super().__init__()
        self.left_val, self.right_val = left_val, right_val
        self.left_color, self.right_color = left_color, right_color
        self.setFixedHeight(8)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        total = self.left_val + self.right_val
        w = self.width()
        p.setBrush(QColor("#eaeef5"))
        p.drawRoundedRect(QRectF(0, 0, w, 8), 4, 4)
        if total > 0:
            lw = w * self.left_val / total
            if lw > 0:
                p.setBrush(QColor(self.left_color))
                p.drawRoundedRect(QRectF(0, 0, max(lw, 4), 8), 4, 4)
            if self.right_val > 0:
                rx = max(0.0, lw + (2 if lw > 0 else 0))
                p.setBrush(QColor(self.right_color))
                p.drawRoundedRect(QRectF(rx, 0, max(w - rx, 4), 8), 4, 4)
        p.end()


def short(value):
    for limit, unit in ((10**9, "B"), (10**6, "M"), (10**3, "K")):
        if value >= limit:
            return f"{value / limit:.2f}".rstrip("0").rstrip(".") + unit
    return str(value)


class Trend(QWidget):
    """Bar chart supporting hourly, daily, weekly, and monthly buckets."""

    def __init__(self, owner, labels_list, values, accent, *, click_days=None):
        super().__init__()
        self.owner = owner
        self.hover_index = -1
        self.labels = list(labels_list)
        self.stats = list(values)
        self.accent = accent
        self.click_days = click_days
        self.values = (
            [item.usd for item in self.stats]
            if owner.by_cost and any(item.missing_fx for item in self.stats)
            else [owner.measure(item) for item in self.stats]
        )
        self.setFixedHeight(92)
        self.setMouseTracking(True)
        if click_days:
            self.setCursor(Qt.PointingHandCursor)

    def bar(self, e):
        return max(
            0, min(len(self.labels) - 1, int(e.position().x() * len(self.labels) / max(1, self.width())))
        )

    def mouseMoveEvent(self, e):
        if not self.labels:
            return
        i = self.bar(e)
        if i != self.hover_index:
            self.hover_index = i
            self.update()
        stats = self.stats[i]
        hit = f"   命中 {stats.cache_hit_rate:.0%}" if stats.cache_hit_rate is not None else ""
        self.setToolTip(
            f"{self.labels[i]}   {stats.total:,} Token   估算 {stats.cost(self.owner.exchange)}{hit}"
        )

    def leaveEvent(self, event):
        self.hover_index = -1
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.click_days:
            i = self.bar(e)
            if 0 <= i < len(self.click_days) and self.click_days[i] is not None:
                self.owner.choose(self.click_days[i], 1)

    def paintEvent(self, e):
        if not self.labels:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(QFont("Segoe UI", 8))
        n = len(self.labels)
        w = self.width() / n
        peak = max(self.values) or 1
        step = 1 if n <= 7 else (4 if n == 24 else 5)
        for i, (lbl, value) in enumerate(zip(self.labels, self.values, strict=True)):
            h = 52 * value / peak
            x = (i + 0.5) * w
            width = min(w * 0.70, 22)
            color = QColor(self.accent)
            if self.hover_index >= 0:
                color.setAlpha(255 if i == self.hover_index else 85)
            elif value < peak:
                color.setAlpha(130)
            p.setPen(Qt.NoPen)
            p.setBrush(color if value else self.palette().mid().color())
            p.drawRoundedRect(
                QRectF(x - width / 2, 65 - max(h, 3), width, max(h, 3)), min(width / 2, 4), min(h / 2, 4)
            )
            p.setPen(self.palette().windowText().color())
            if i % step == 0 or (n <= 12 and i == n - 1):
                p.drawText(QRectF(x - 21, 67, 42, 20), Qt.AlignCenter, lbl)
            if value > 0 and value == peak and self.values.index(peak) == i:
                p.drawText(
                    QRectF(max(0, min(self.width() - 62, x - 31)), 0, 62, 14),
                    Qt.AlignCenter,
                    self.stats[i].cost(self.owner.exchange) if self.owner.by_cost else short(value),
                )
        p.end()


class SpendTrend(QWidget):
    def __init__(self, days, report, accent):
        super().__init__()
        self.days, self.report, self.accent = days, report, accent
        self.values = [float(report.daily_spend.get(str(d), 0)) for d in days]
        self.setFixedHeight(92)
        self.setMouseTracking(True)

    def bar(self, e):
        return max(
            0, min(len(self.days) - 1, int(e.position().x() * len(self.days) / max(1, self.width())))
        )

    def mouseMoveEvent(self, e):
        i = self.bar(e)
        key = str(self.days[i])
        spend = self.report.daily_spend.get(key, Decimal(0))
        topup = self.report.daily_topup.get(key, Decimal(0))
        other = self.report.daily_other.get(key, Decimal(0))
        end_bal = self.report.daily_end.get(key)
        tip = f"{key}   约消费 {self.report.money(spend)}"
        if topup > 0:
            tip += f"   充值/赠金 +{self.report.money(topup)}"
        if other > 0:
            tip += f"   其他变动 {self.report.money(other)}"
        if end_bal is not None:
            tip += f"   日末余额 {self.report.money(end_bal)}"
        self.setToolTip(tip)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(QFont("Segoe UI", 8))
        w = self.width() / len(self.days)
        peak = max(self.values) or 1.0
        for i, (day, value) in enumerate(zip(self.days, self.values, strict=True)):
            h = 52 * value / peak
            x = (i + 0.5) * w
            width = min(w * 0.70, 22)
            color = QColor(self.accent)
            if value < peak:
                color.setAlpha(135)
            p.setPen(Qt.NoPen)
            p.setBrush(color if value > 0 else self.palette().mid().color())
            p.drawRoundedRect(
                QRectF(x - width / 2, 65 - max(h, 3), width, max(h, 3)),
                min(width / 2, 4),
                min(h / 2, 4),
            )
            p.setPen(self.palette().windowText().color())
            if len(self.days) <= 7 or i % 5 == 0:
                p.drawText(
                    QRectF(x - 19, 67, 38, 20),
                    Qt.AlignCenter,
                    day.strftime("%m/%d") if len(self.days) <= 7 else str(day.day),
                )
            if value > 0 and value == peak and self.values.index(peak) == i:
                p.drawText(
                    QRectF(max(0, min(self.width() - 68, x - 34)), 0, 68, 14),
                    Qt.AlignCenter,
                    self.report.money(self.report.daily_spend.get(str(day), Decimal(0))),
                )
        p.end()


class PricingDialog(QDialog):
    """Manage historical model prices, custom USD->CNY exchange rates, and opt-in online rate sync."""

    def __init__(self, dashboard):
        super().__init__(dashboard.panel)
        self.dash = dashboard
        self.c = dashboard.c
        self.setWindowTitle("TriPet · 历史价格表与汇率")
        self.resize(560, 560)
        pal = dashboard.panel.pet.behavior.palette
        self.setStyleSheet(theme_style(pal))

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Exchange rate card
        ec = card(root, 12)
        ec.addWidget(label("汇率管理  ·  USD → CNY（按事件当日匹配）", 14, bold=True))
        self.fx_day = QLineEdit(date.today().isoformat())
        self.fx_day.setMaximumWidth(112)
        self.fx_rate = NumberBox()
        self.fx_rate.setRange(0, 100)
        self.fx_rate.setDecimals(4)
        self.fx_rate.setSpecialValueText("显示美元")
        self.fx_rate.setValue(self.dash.exchange)
        self.fx_status = label(
            "设为 0 显示美元；点击「获取在线汇率」按需联网拉取，不会后台静默请求。", 11, MUTED
        )
        self.fx_status.setWordWrap(True)
        self._fx_pending = False
        self.fx_fetch = button("获取在线汇率", self.fetch_online_fx, "pill")
        self.fx_save = button("保存汇率", self.save_fx, "primary")
        self.c.result.connect(self._on_fx)
        self.finished.connect(self._cancel_fx)
        ec.addLayout(
            row(
                label("生效日", 12, MUTED),
                self.fx_day,
                self.fx_rate,
                self.fx_save,
                self.fx_fetch,
            )
        )
        ec.addWidget(self.fx_status)

        # Price entry editor card
        pc = card(root, 12)
        pc.addWidget(label("新增 / 覆盖历史单价（USD / 1M Token）", 14, bold=True))
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("模型名，例如 gpt-6.2-sol")
        self.day_edit = QLineEdit(date.today().isoformat())
        self.day_edit.setMaximumWidth(112)
        pc.addLayout(
            row(label("模型", 12, MUTED), self.model_edit, label("生效日", 12, MUTED), self.day_edit)
        )

        self.p_in = NumberBox()
        self.p_cr = NumberBox()
        self.p_cw = NumberBox()
        self.p_out = NumberBox()
        for box in (self.p_in, self.p_cr, self.p_cw, self.p_out):
            box.setRange(0, 10000)
            box.setDecimals(4)
        self.p_in.setValue(2.0)
        self.p_cr.setValue(0.1)
        self.p_cw.setValue(2.5)
        self.p_out.setValue(10.0)
        pc.addLayout(
            row(
                label("输入", 11, MUTED),
                self.p_in,
                label("缓存读", 11, MUTED),
                self.p_cr,
                label("缓存写", 11, MUTED),
                self.p_cw,
                label("输出", 11, MUTED),
                self.p_out,
            )
        )
        pc.addLayout(
            row(
                label("成本按事件发生日期匹配最近一条 ≤ 当日的单价。", 11, MUTED),
                None,
                button("保存单价", self.save_price, "primary"),
            )
        )

        # Scrollable historical list
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self.scroll, 1)
        root.addLayout(row(None, button("关闭", self.accept, "quiet")))
        self.rebuild_list()

    def save_fx(self):
        val = self.fx_rate.value()
        if val <= 0:
            self.dash.convert(0)
            self.fx_status.setText("已恢复美元显示。")
            return
        try:
            self.c.pricing.set_exchange_rate(self.fx_day.text(), val, source="manual")
            self.dash.convert(val)
            self.fx_status.setText(f"已保存 {self.fx_day.text().strip()} 起汇率 1 USD = ¥{val:.4f}。")
            self.rebuild_list()
        except ValueError as exc:
            self.fx_status.setText(str(exc))

    def _cancel_fx(self, _result):
        self._fx_pending = False

    def _set_fx_busy(self, busy):
        self._fx_pending = busy
        for widget in (self.fx_fetch, self.fx_save, self.fx_rate, self.fx_day):
            widget.setEnabled(not busy)

    def fetch_online_fx(self):
        if not self.c.optional_network:
            self.fx_status.setText("已在隐私与数据中关闭可选联网。")
            return
        if self._fx_pending:
            return
        if "exchange_rate" in self.c.busy:
            self.fx_status.setText("上一次查询尚未结束，请稍后再试。")
            return
        self.fx_status.setText("正在联网获取最新 USD → CNY 汇率…")
        self._set_fx_busy(True)
        self.c.submit("exchange_rate", fetch_online_usd_cny)

    def _on_fx(self, key, value):
        if key != "exchange_rate" or not self._fx_pending:
            return
        self._set_fx_busy(False)
        if isinstance(value, Exception):
            self.fx_status.setText("在线汇率获取失败，已保留原有汇率。")
            return
        rate, src = value
        today_s = date.today().isoformat()
        self.c.pricing.set_exchange_rate(today_s, rate, source="online")
        self.fx_day.setText(today_s)
        self.fx_rate.setValue(rate)
        self.dash.convert(rate)
        self.fx_status.setText(f"在线汇率已更新：1 USD = ¥{rate:.4f}（来源：{src.split('/')[2]}）")
        self.rebuild_list()

    def save_price(self):
        try:
            self.c.pricing.set_price(
                self.model_edit.text(),
                self.day_edit.text(),
                self.p_in.value(),
                self.p_cr.value(),
                self.p_cw.value(),
                self.p_out.value(),
            )
            self.dash.panel.select(1)
            self.rebuild_list()
        except ValueError as exc:
            QMessageBox.warning(self, "单价无效", str(exc))

    def delete_price(self, model: str, day_s: str):
        self.c.pricing.delete_price(model, day_s)
        self.dash.panel.select(1)
        self.rebuild_list()

    def rebuild_list(self):
        box = QWidget()
        body = QVBoxLayout(box)
        body.setContentsMargins(0, 0, 4, 0)
        body.setSpacing(6)

        fx_rows = self.c.pricing.list_exchange_rates()
        if fx_rows:
            fc = card(body, 10)
            fc.addWidget(label("历史汇率记录", 12, bold=True))
            for item in fx_rows[:12]:
                src = "在线" if item.source == "online" else "手动"
                fc.addLayout(
                    row(
                        label(item.effective_from, 11, MUTED),
                        label(f"1 USD = ¥{item.rate:.4f}", 12, bold=True),
                        label(src, 11, OK if item.source == "online" else MUTED),
                        None,
                    )
                )

        pc = card(body, 10)
        pc.addWidget(label("模型历史价格表（USD / 1M Token）", 12, bold=True))
        for item in self.c.pricing.list_prices():
            tag = "自定义" if item.source == "user" else "内置"
            items = [
                label(
                    f"{item.model}  ({item.effective_from} · {tag})", 11, bold=(item.source == "user")
                ),
                None,
                label(
                    f"入 {item.input_usd:g} / 读 {item.cache_read_usd:g} / 写 {item.cache_write_usd:g} / 出 {item.output_usd:g}",
                    11,
                    MUTED,
                ),
            ]
            if item.source == "user":
                items.append(
                    button(
                        "删",
                        lambda m=item.model, d=item.effective_from: self.delete_price(m, d),
                        "quiet",
                    )
                )
            pc.addLayout(row(*items))
        body.addStretch()
        old = self.scroll.takeWidget()
        if old is not None:
            old.deleteLater()
        self.scroll.setWidget(box)


PLATFORMS = (
    ("all", "全部"),
    ("Codex", "Codex"),
    ("Antigravity", "Antigravity"),
    ("DeepSeek", "DeepSeek"),
)

GRANULARITIES = (
    ("hour", "小时"),
    ("day", "按日"),
    ("week", "按周"),
    ("month", "按月"),
)


class Dashboard:
    def __init__(self, panel):
        self.panel = panel
        self.c = panel.c
        self.end = None
        self.span = 1
        self.month = None
        self.group = 0
        self.by_cost = False
        self.granularity = "hour"  # hour | day | week | month
        self.ds_currency = None
        self.platform = self.c.store.get("usage_platform", "all")
        if self.platform not in {k for k, _ in PLATFORMS}:
            self.platform = "all"
        self.exchange = self.c.store.get("exchange", 0)

    def select_platform(self, value):
        self.platform = value
        self.c.store.set("usage_platform", value)
        self.panel.select(1)

    def choose(self, day, span):
        self.month = None
        self.span = span
        self.end = None if day == date.today() else day
        if span == 1 and self.granularity not in ("hour", "day"):
            self.granularity = "hour"
        elif span > 1 and self.granularity == "hour":
            self.granularity = "day"
        self.panel.select(1)

    def set_granularity(self, mode: str):
        self.granularity = mode
        self.panel.select(1)

    def select_ds_currency(self, cur: str):
        self.ds_currency = cur
        self.panel.select(1)

    def calendar(self, month):
        self.month = month.replace(day=1)
        self.panel.select(1)

    def month_view(self, body, accent):
        month = self.month
        last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
        daily = self.c.usage.report(month, last, self.platform, exchange=self.exchange)
        c = card(body)
        back = button("‹", lambda: self.calendar(month - timedelta(days=1)))
        forward = button("›", lambda: self.calendar(last + timedelta(days=1)))
        forward.setEnabled(last < date.today())
        c.addLayout(row(back, None, label(month.strftime("%Y 年 %m 月"), 15, bold=True), None, forward))
        grid = QGridLayout()
        grid.setSpacing(4)
        for col, text in enumerate("一二三四五六日"):
            grid.addWidget(label(text, 11, MUTED), 0, col, Qt.AlignCenter)
        peak = max([v.total for v in daily.days.values()] + [1])
        for d in range(1, last.day + 1):
            day = month.replace(day=d)
            amount = daily.days[str(day)].total
            cell = button(str(d), lambda dt=day: self.choose(dt, 1))
            cell.setToolTip(
                f"{day}   {amount:,} Token   估算 {daily.days[str(day)].cost(self.exchange)}"
            )
            cell.setFixedSize(39, 33)
            cell.setEnabled(day <= date.today())
            color = QColor(accent)
            color.setAlpha(20 + round(210 * (amount / peak) ** 0.5))
            pal = self.panel.pet.behavior.palette
            foreground = pal.inverse if color.alpha() > 150 else pal.ink
            if day > date.today():
                foreground = pal.muted
            edge = accent if day == date.today() else "transparent"
            cell.setStyleSheet(
                f"QPushButton{{padding:0;border:1px solid {edge};background:{color.name(QColor.HexArgb)};color:{foreground};border-radius:8px;}} QPushButton:hover{{border-color:{accent};}}"
            )
            grid.addWidget(cell, (month.weekday() + d - 1) // 7 + 1, day.weekday())
        c.addLayout(grid)
        c.addLayout(
            row(
                label("本月 " + short(daily.total.total) + " Token", 13, accent, True),
                None,
                label("估算 " + daily.total.cost(self.exchange), 13),
            )
        )
        c.addWidget(label("颜色越深，用量越高。点击日期查看日报。", 11, MUTED))

    def _trend_series(self, end: date, report):
        if self.granularity == "hour":
            day_rep = (
                report
                if self.span == 1
                else self.c.usage.report(end, end, self.platform, exchange=self.exchange)
            )
            labels_list = [f"{hr:02d}" for hr in range(24)]
            stats = [day_rep.hours.get(f"{hr:02d}", Totals()) for hr in range(24)]
            return f"{end.strftime('%m/%d')} 24 小时分布", labels_list, stats, None
        if self.granularity == "week":
            start_d = end - timedelta(days=55)
            rep = self.c.usage.report(start_d, end, self.platform, exchange=self.exchange)
            weeks = []
            seen = set()
            for i in range(56):
                d = start_d + timedelta(days=i)
                iy, iw, _ = d.isocalendar()
                key = f"{iy}-W{iw:02d}"
                if key not in seen:
                    seen.add(key)
                    weeks.append(key)
            weeks = weeks[-8:]
            labels_list = [w.split("-")[1] for w in weeks]
            stats = [rep.weeks.get(w, Totals()) for w in weeks]
            return "近 8 周趋势", labels_list, stats, None
        if self.granularity == "month":
            months = []
            y, m = end.year, end.month
            for _ in range(6):
                months.append(f"{y:04d}-{m:02d}")
                m -= 1
                if m == 0:
                    m = 12
                    y -= 1
            months.reverse()
            first_y, first_m = map(int, months[0].split("-"))
            rep = self.c.usage.report(
                date(first_y, first_m, 1), end, self.platform, exchange=self.exchange
            )
            labels_list = [mk[5:] + "月" for mk in months]
            stats = [rep.months.get(mk, Totals()) for mk in months]
            return "近 6 月趋势", labels_list, stats, None

        count = max(self.span, 7)
        days = [end - timedelta(days=i) for i in reversed(range(count))]
        series = (
            report
            if self.span == count
            else self.c.usage.report(days[0], end, self.platform, exchange=self.exchange)
        )
        labels_list = [d.strftime("%m/%d") if len(days) <= 7 else str(d.day) for d in days]
        stats = [series.days[str(d)] for d in days]
        return f"{count} 天趋势", labels_list, stats, days

    def build(self, body):
        today = date.today()
        end = self.end or today
        start = end - timedelta(days=self.span - 1)
        accent = self.panel.pet.behavior.colors[0]
        p_buttons = [
            button(
                title,
                lambda p=key: self.select_platform(p),
                "primary" if self.platform == key else "",
            )
            for key, title in PLATFORMS
        ]
        body.addLayout(row(*p_buttons))
        buttons = []
        for span, title in [(1, "今日"), (7, "近 7 天"), (30, "近 30 天")]:
            selected = not self.month and end == today and span == self.span
            buttons.append(
                button(title, lambda days=span: self.choose(today, days), "primary" if selected else "")
            )
        if self.platform != "DeepSeek":
            buttons.append(
                button(
                    "日历", lambda: self.calendar(end), "primary" if self.month or end != today else ""
                )
            )
        body.addLayout(row(*buttons))
        if not self.month:
            before = button("‹ 前一天", lambda: self.choose(end - timedelta(days=1), self.span), "pill")
            after = button("后一天 ›", lambda: self.choose(end + timedelta(days=1), self.span), "pill")
            after.setEnabled(end < today)
            before.setEnabled(start > date.min)
            body.addLayout(row(before, None, label(f"截至 {end:%Y-%m-%d}", 12, bold=True), None, after))
        if self.platform == "DeepSeek":
            self.deepseek_view(body, today, end, start)
            return
        if self.month:
            self.month_view(body, accent)
            return
        try:
            energy = self.c.usage.today_focus(today)
            self.c.energy = energy
        except OSError:
            energy = self.c.energy
        ec = card(body, 10)
        ec.addLayout(
            row(
                label(f"专注 {energy.focus_text}", 13, "#29284a", True),
                None,
                label(f"今日累计 {short(energy.tokens)} Token", 12, accent, True),
            )
        )
        ec.addWidget(
            label(
                f"{energy.turns} 轮协作  ·  {energy.sessions} 个会话",
                11,
                MUTED,
            )
        )
        if self.span == 1 and self.c.journal.enabled:
            entries = self.c.journal.daily_rows(end)
            if entries:
                jc = card(body, 10)
                jc.addLayout(
                    row(
                        label("✦ 陪伴手账", 13, accent, True),
                        None,
                        button("清除", self._clear_journal, "quiet"),
                        button("关闭", self._disable_journal, "quiet"),
                    )
                )
                for entry in entries:
                    jc.addLayout(
                        row(
                            label(entry.role, 12, bold=True),
                            None,
                            label(
                                f"陪伴 {entry.duration_text} · {entry.turns} 轮 · {entry.interactions} 次互动",
                                11,
                                MUTED,
                            ),
                        )
                    )
                    note_lbl = label(entry.summary, 11, MUTED)
                    note_lbl.setWordWrap(True)
                    jc.addWidget(note_lbl)
        report = self.c.usage.report(start, end, self.platform, exchange=self.exchange)
        a = report.total
        c = card(body, 12)
        suffix = (
            end.strftime("%m/%d")
            if start == end
            else start.strftime("%m/%d") + " – " + end.strftime("%m/%d")
        )
        plat_label = {"all": "全部平台", "Codex": "Codex", "Antigravity": "Antigravity"}.get(
            self.platform, self.platform
        )
        rate_str = (
            f"速率 {short(int(report.rate_per_min))}/分"
            if report.rate_per_min > 0
            else f"近 1 分 {short(report.minute)}"
        )
        c.addLayout(
            row(
                label(f"{plat_label}  ·  {suffix}", 12, MUTED, True),
                None,
                label(rate_str, 11, accent),
            )
        )
        c.addLayout(
            row(
                label(short(a.total) + " Token", 21, "#29284a", True),
                None,
                label("估算 " + a.cost(self.exchange), 14, accent, True),
            )
        )
        hit = f"{a.cache_hit_rate:.1%}" if a.cache_hit_rate is not None else "—"
        c.addLayout(
            row(
                label("输入 " + short(a.inp), 12),
                None,
                label("输出 " + short(a.out), 12),
                None,
                label("命中 " + hit, 12),
            )
        )
        c.addWidget(
            label(
                f"缓存读取 {short(a.cached)}  ·  推理 {short(a.reasoning)}  ·  {len(a.sessions)} 会话",
                11,
                MUTED,
            )
        )
        if a.unknown:
            c.addWidget(label(f"* {short(a.unknown)} Token 缺少单价（金额不完整）", 11, WARN))
        if not a.total:
            c.addWidget(
                label(
                    "正在索引本机记录…" if "usage" in self.c.busy else (
                        "所选日期没有本机用量记录，试试近 7 天。" if self.c.read_logs else "日志读取已关闭，可在隐私与数据中开启。"
                    ),
                    12,
                    MUTED,
                )
            )
        c.addLayout(
            row(
                button("日报", lambda: self.show_work_report("daily", end, end)),
                button("周报", lambda: self.show_work_report("weekly", *week_range(end)), "quiet"),
                button("复制", lambda: self.copy(report), "quiet"),
                None,
                button("价表/汇率", self.open_pricing, "pill"),
            )
        )
        c.addLayout(
            row(
                label("脱敏导出", 11, MUTED),
                button("CSV", lambda: self.export(report), "quiet"),
                button("Markdown", lambda: self.export_md(start, end), "quiet"),
                button("PNG 卡片", lambda: self.export_png(start, end), "quiet"),
                None,
            )
        )
        if self.platform == "all":
            rc = report.platforms["Codex"].total
            ra = report.platforms["Antigravity"].total
            if rc or ra:
                s = card(body, 10)
                total_both = rc + ra
                s.addLayout(
                    row(
                        label(
                            f"● Codex  {short(rc)} ({rc / total_both:.0%})", 12, COLORS["Codex"], True
                        ),
                        None,
                        label(
                            f"● Antigravity  {short(ra)} ({ra / total_both:.0%})",
                            12,
                            COLORS["Antigravity"],
                            True,
                        ),
                    )
                )
                s.addWidget(SplitBar(rc, ra, COLORS["Codex"], COLORS["Antigravity"]))

        # Multi-granularity trend card (Hour / Day / Week / Month)
        tc = card(body, 10)
        t_title, t_labels, t_stats, t_days = self._trend_series(end, report)
        tc.addLayout(
            row(
                label(t_title, 13, bold=True),
                None,
                button("Token", lambda: self.metric(False), "quiet" if self.by_cost else "primary"),
                button("费用", lambda: self.metric(True), "primary" if self.by_cost else "quiet"),
            )
        )
        g_row = QHBoxLayout()
        g_row.setSpacing(4)
        for gkey, glabel in GRANULARITIES:
            g_row.addWidget(
                button(
                    glabel,
                    lambda m=gkey: self.set_granularity(m),
                    "primary" if self.granularity == gkey else "quiet",
                )
            )
        g_row.addStretch()
        tc.addLayout(g_row)
        tc.addWidget(Trend(self, t_labels, t_stats, accent, click_days=t_days))

        if a.total:
            rc_card = card(body)
            buttons = [
                button(text, lambda v=i: self.show_group(v), "primary" if self.group == i else "")
                for i, text in enumerate(("项目排行", "模型占比", "会话"))
            ]
            rc_card.addLayout(row(*buttons))
            group = (report.projects, report.models, report.threads)[self.group]
            measure = (lambda item: item.usd) if self.by_cost and a.missing_fx else self.measure
            sort_key = (
                (lambda e: (-e[1].usd, -e[1].total))
                if self.group == 0 and self.by_cost
                else (lambda e: -measure(e[1]))
            )
            for name, stats in sorted(group.items(), key=sort_key):
                display = (
                    sanitize_project(name)
                    if self.group == 0
                    else (name[:12] if self.group == 2 else name)
                )
                title = label("", 12)
                title.setText(title.fontMetrics().elidedText(display, Qt.ElideMiddle, 128))
                title.setToolTip(name)
                if self.group == 1:
                    sub_txt = f"{short(stats.total)} ({stats.total / a.total:.0%})"
                else:
                    sub_txt = short(stats.total)
                rc_card.addLayout(
                    row(
                        title,
                        None,
                        label(sub_txt, 11, MUTED),
                        label(stats.cost(self.exchange), 12, accent, True),
                    )
                )
                bar = QProgressBar()
                bar.setFixedHeight(5)
                bar.setTextVisible(False)
                bar.setRange(0, 1000)
                bar.setValue(round(1000 * measure(stats) / (measure(a) or 1)))
                bar.setStyleSheet(
                    f"QProgressBar{{background:{self.panel.pet.behavior.palette.subtle};border:0}} QProgressBar::chunk{{background:{accent}}}"
                )
                rc_card.addWidget(bar)
        if self.platform == "Codex":
            fc = card(body)
            fc.addLayout(
                row(
                    label("折算汇率  ·  USD → CNY", 13, bold=True),
                    None,
                    button("历史价表与在线汇率", self.open_pricing, "pill"),
                )
            )
            rate = NumberBox()
            rate.setRange(0, 100)
            rate.setDecimals(4)
            rate.setSpecialValueText("显示美元")
            rate.setValue(self.exchange)
            fc.addLayout(row(rate, button("应用", lambda: self.apply_today(rate.value()))))
            fc.addWidget(label("按事件当日价格与汇率估算，和订阅账单可能不同。", 11, MUTED))
        if self.platform == "all":
            ds_cur = None
            snapshot = self.c.data.get("DeepSeek")
            if snapshot and snapshot.balances:
                ds_cur = snapshot.balances[0].currency
            ds_today = self.c.usage.deepseek_spend(today, today, ds_cur)
            ds_week = self.c.usage.deepseek_spend(today - timedelta(days=6), today, ds_cur)
            if ds_today.latest is not None or ds_week.samples:
                dc = card(body, 10)
                dc.addLayout(
                    row(
                        label("● DeepSeek  ·  余额消费", 13, COLORS["DeepSeek"], True),
                        None,
                        button("明细 ›", lambda: self.select_platform("DeepSeek"), "quiet"),
                    )
                )
                dc.addLayout(
                    row(
                        label("今日约 " + ds_today.money(ds_today.total_spend), 13, "#29284a", True),
                        None,
                        label(
                            "近 7 天约 " + ds_week.money(ds_week.total_spend),
                            12,
                            COLORS["DeepSeek"],
                            True,
                        ),
                    )
                )
                if ds_today.latest is not None:
                    dc.addWidget(
                        label(
                            f"当前余额 {ds_today.money(ds_today.latest)} · 按密钥与币种隔离估算",
                            11,
                            MUTED,
                        )
                    )

    def deepseek_view(self, body, today, end, start):
        ds_color = COLORS["DeepSeek"]
        snapshot = self.c.data.get("DeepSeek")
        curs = self.c.usage.deepseek_currencies()
        if snapshot and snapshot.balances:
            for b in snapshot.balances:
                if b.currency not in curs:
                    curs.append(b.currency)
        if not curs:
            curs = ["CNY"]
        cur = self.ds_currency if self.ds_currency in curs else curs[0]
        if len(curs) > 1:
            body.addLayout(
                row(
                    label("币种隔离", 11, MUTED),
                    *[
                        button(
                            c_code,
                            lambda cc=c_code: self.select_ds_currency(cc),
                            "primary" if cur == c_code else "quiet",
                        )
                        for c_code in curs
                    ],
                    None,
                )
            )
        rep = self.c.usage.deepseek_spend(start, end, cur)
        disc = deepseek_discount()
        suffix = (
            end.strftime("%m/%d")
            if start == end
            else start.strftime("%m/%d") + " – " + end.strftime("%m/%d")
        )
        c = card(body, 12)
        badge = label(disc.badge, 11, OK if disc.off_peak else WARN, True)
        badge.setToolTip(disc.tooltip)
        c.addLayout(row(label(f"DeepSeek ({cur})  ·  {suffix}", 12, MUTED, True), None, badge))
        c.addLayout(
            row(
                label("约 " + rep.money(rep.total_spend), 21, "#29284a", True),
                None,
                label(
                    "余额 " + rep.money(rep.latest) if rep.latest is not None else "暂无采样",
                    13,
                    ds_color,
                    True,
                ),
            )
        )
        if snapshot and snapshot.balances:
            b = next((x for x in snapshot.balances if x.currency == cur), snapshot.balances[0])
            if b.currency == cur:
                c.addLayout(
                    row(
                        label("充值 " + b.money(b.paid), 12, "#464a66"),
                        10,
                        label("赠金 " + b.money(b.gift), 12, MUTED),
                        None,
                        label(f"{rep.samples} 次采样", 11, MUTED),
                    )
                )
        if rep.paid_topup > 0:
            c.addWidget(label(f"期间充值增加：+{rep.money(rep.paid_topup)}（已排除出消费）", 11, OK))
        if rep.gift_grant > 0:
            c.addWidget(label(f"期间赠金增加：+{rep.money(rep.gift_grant)}（独立列示）", 11, OK))
        if rep.gift_other > 0:
            c.addWidget(
                label(f"赠金减少/过期：{rep.money(rep.gift_other)}（未计入充值消费）", 11, MUTED)
            )
        if rep.anomaly_count > 0:
            c.addWidget(
                label(
                    f"异常跳变：{rep.anomaly_count} 次，合计 {rep.money(rep.anomaly)}（独立列示）",
                    11,
                    WARN,
                )
            )
        note = label(
            "按密钥标识与币种严格隔离，仅统计充值余额下降估算消费；充值、赠金变动与异常跳变独立列示。",
            11,
            MUTED,
        )
        note.setWordWrap(True)
        c.addWidget(note)
        c.addLayout(
            row(
                button("导出 Markdown", lambda: self.export_md(start, end), "quiet"),
                button("导出 PNG", lambda: self.export_png(start, end), "quiet"),
                None,
            )
        )

        count = max(self.span, 7)
        days = [end - timedelta(days=i) for i in reversed(range(count))]
        series = rep if self.span == count else self.c.usage.deepseek_spend(days[0], end, rep.currency)
        tc = card(body, 10)
        tc.addLayout(
            row(
                label(f"{count} 天消费趋势", 13, bold=True),
                None,
                label("合计约 " + series.money(series.total_spend), 11, ds_color, True),
            )
        )
        tc.addWidget(SpendTrend(days, series, ds_color))

        seen_days = sorted(
            set(series.daily_end) | set(series.daily_spend) | set(series.daily_topup),
            reverse=True,
        )
        if seen_days:
            dc = card(body, 10)
            dc.addWidget(label("每日余额、消费与充值", 13, bold=True))
            for day_key in seen_days[:14]:
                sp = series.daily_spend.get(day_key, Decimal(0))
                tp = series.daily_topup.get(day_key, Decimal(0))
                bal = series.daily_end.get(day_key)
                extra = f" · +{series.money(tp)}" if tp > 0 else ""
                dc.addLayout(
                    row(
                        label(day_key, 12, MUTED),
                        None,
                        label(
                            "消费 " + series.money(sp) + extra, 12, ds_color if sp > 0 else MUTED, sp > 0
                        ),
                        10,
                        label("余 " + series.money(bal) if bal is not None else "", 12, "#464a66"),
                    )
                )

    def open_pricing(self):
        dlg = PricingDialog(self)
        dlg.exec()
        dlg.deleteLater()

    def measure(self, stats):
        if not self.by_cost:
            return stats.total
        if self.exchange and stats.has_cny:
            return stats.cny
        return stats.usd

    def metric(self, cost):
        self.by_cost = cost
        self.panel.select(1)

    def show_group(self, value):
        self.group = value
        self.panel.select(1)

    def apply_today(self, rate):
        if rate > 0:
            self.c.pricing.set_exchange_rate(date.today(), rate, source="manual")
        self.convert(rate)

    def convert(self, rate):
        if rate > 0:
            rate = self.c.pricing.rate_for(date.today()) or rate
        self.exchange = rate
        self.c.store.set("exchange", rate)
        self.panel.select(1)

    def _clear_journal(self):
        if QMessageBox.question(self.panel, "清除陪伴手账", "清除所有陪伴手账统计？") == QMessageBox.Yes:
            self.c.journal.clear()
            self.panel.select(1)

    def _disable_journal(self):
        self.c.journal.set_enabled(False)
        self.panel.select(1)

    def _report_text(self, report):
        text = report.summary(self.exchange)
        if report.start == report.end and self.c.journal.enabled:
            jtxt = self.c.journal.daily_text(report.end)
            if jtxt:
                text = text + "\n\n" + jtxt
        return text

    def copy(self, report):
        QGuiApplication.clipboard().setText(self._report_text(report))
        self.panel.footer.setText("已复制用量报告")

    def show_work_report(self, kind: str, start: date, end: date):
        wr = build_work_report(
            self.c.usage,
            start,
            end,
            kind=kind,
            platform=self.platform,
            exchange=self.exchange,
            journal=self.c.journal,
        )
        box = QMessageBox(self.panel)
        box.setWindowTitle(wr.title)
        box.setTextFormat(Qt.PlainText)
        box.setText(wr.to_text())
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.exec()

    def details(self, report):
        box = QMessageBox(self.panel)
        plat = {"all": "全部平台", "Codex": "Codex", "Antigravity": "Antigravity"}.get(
            report.platform, report.platform
        )
        box.setWindowTitle(f"TriPet · {plat} 用量")
        box.setTextFormat(Qt.PlainText)
        box.setText(self._report_text(report))
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.exec()

    def export(self, report):
        tag = "" if report.platform == "all" else "-" + report.platform
        path, _ = QFileDialog.getSaveFileName(
            self.panel,
            "保存脱敏 CSV 用量报告",
            f"TriPet{tag}-{report.start}-{report.end}.csv",
            "CSV (*.csv)",
        )
        if path:
            try:
                export_csv(report, path, exchange=self.exchange)
                self.panel.footer.setText("已保存脱敏 CSV 报告")
            except OSError:
                QMessageBox.warning(self.panel, "无法保存", "请检查目录权限及文件占用。")

    def export_md(self, start: date, end: date):
        kind = "daily" if start == end else "weekly"
        wr = build_work_report(
            self.c.usage,
            start,
            end,
            kind=kind,
            platform=self.platform,
            exchange=self.exchange,
            journal=self.c.journal,
        )
        tag = "" if self.platform == "all" else "-" + self.platform
        path, _ = QFileDialog.getSaveFileName(
            self.panel,
            "保存脱敏 Markdown 报告",
            f"TriPet{tag}-{start}-{end}.md",
            "Markdown (*.md)",
        )
        if path:
            try:
                export_markdown(wr, path)
                self.panel.footer.setText("已保存脱敏 Markdown 报告")
            except OSError:
                QMessageBox.warning(self.panel, "无法保存", "请检查目录权限及文件占用。")

    def export_png(self, start: date, end: date):
        kind = "daily" if start == end else "weekly"
        wr = build_work_report(
            self.c.usage,
            start,
            end,
            kind=kind,
            platform=self.platform,
            exchange=self.exchange,
            journal=self.c.journal,
        )
        tag = "" if self.platform == "all" else "-" + self.platform
        path, _ = QFileDialog.getSaveFileName(
            self.panel,
            "保存脱敏 PNG 报告卡片",
            f"TriPet{tag}-{start}-{end}.png",
            "PNG (*.png)",
        )
        if path:
            try:
                pal = self.panel.pet.behavior.palette
                render_report_png(wr, path, accent=pal.accent, dark=pal.dark)
                self.panel.footer.setText("已保存脱敏 PNG 报告")
            except OSError:
                QMessageBox.warning(self.panel, "无法保存", "请检查目录权限及文件占用。")
