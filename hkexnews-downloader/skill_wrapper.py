"""
skill_wrapper.py — 披露易公告查询 AI Agent 包装器
=================================================

【定位】
承接 LLM 的自然语言指令，将模糊意图（"查年报""下季报""批量下载"）转换为精准的
API 查询参数，同时负责输出格式化。用户无需感知底层接口细节。

【与 hkexnews_downloader.py 的分工】
  • hkexnews_downloader.py  → 底层引擎：API 请求、字段解析、PDF 下载
  • skill_wrapper.py        → 上层业务：意图识别、日期窗格、批量循环、格式化输出

【支持的语言】
  披露易有英文(E)和中文(C)两套数据，接口返回以请求 lang 参数为准。
  中文标题从 LONG_TEXT 字段取，英文标题从 TITLE 字段取。

【API 已知限制】
  1. stockId 精确过滤对部分股票失效 → 自动降级为关键词搜索
  2. fromDate/toDate 服务器端过滤不可靠 → 同时做客户端过滤
  3. API 默认返回最近 ~4 个月缓存数据，更旧的披露需翻页
"""

from hkexnews_downloader import HkexNewsDownloader
import os
import time
import requests
from datetime import datetime, timedelta, date
from typing import List, Dict, Optional, Tuple


# ─────────────────────────────────────────────────────────────────────────────
# 日期窗格计算器
# ─────────────────────────────────────────────────────────────────────────────

def _fmt_yyyymmdd(dt: datetime) -> str:
    """datetime → YYYYMMDD 字符串（披露易 API 格式）"""
    return dt.strftime("%Y%m%d")


def smart_date_calculator(
    target_year: int = None,
    days_back: int = None,
    category: str = "all",
) -> Tuple[str, str]:
    """
    精准计算财报披露法定窗口期（年报、次年中报、季度季报）。
    注意：由于披露易 API 日期过滤不可靠，此处返回的日期用于客户端过滤。
    """
    now = datetime.now()

    if target_year is not None:
        if category == "annual_report":
            return _fmt_yyyymmdd(datetime(target_year + 1, 1, 1)), \
                   _fmt_yyyymmdd(datetime(target_year + 1, 6, 30))
        elif category == "interim_report":
            return _fmt_yyyymmdd(datetime(target_year, 7, 1)), \
                   _fmt_yyyymmdd(datetime(target_year, 10, 31))
        elif category == "quarterly_report":
            return _fmt_yyyymmdd(datetime(target_year, 4, 1)), \
                   _fmt_yyyymmdd(datetime(target_year, 11, 30))
        else:
            return _fmt_yyyymmdd(datetime(target_year, 1, 1)), \
                   _fmt_yyyymmdd(datetime(target_year + 1, 6, 30))
    elif days_back is not None:
        end_dt = now
        start_dt = now - timedelta(days=days_back)
        return _fmt_yyyymmdd(start_dt), _fmt_yyyymmdd(end_dt)
    else:
        end_dt = now
        start_dt = now - timedelta(days=180)
        return _fmt_yyyymmdd(start_dt), _fmt_yyyymmdd(end_dt)


# ─────────────────────────────────────────────────────────────────────────────
# 工具函数
# ─────────────────────────────────────────────────────────────────────────────

def _parse_api_date(date_str: str) -> Optional[date]:
    """
    将 API 返回的 DD/MM/YYYY HH:MM 格式（香港/英国习惯）转为 date 对象
    例如 "08/04/2025 17:04" → 2025-04-08（4月8日，非8月4日）
    """
    try:
        parts = date_str.split(" ")[0].split("/")
        if len(parts) == 3:
            # DD/MM/YYYY 格式
            return date(int(parts[2]), int(parts[1]), int(parts[0]))
    except Exception:
        pass
    return None


def _client_filter_by_date(
    announcements: List[Dict],
    start_date: str,   # YYYYMMDD
    end_date: str,     # YYYYMMDD
) -> List[Dict]:
    """
    客户端日期过滤：API 返回的 date_time 格式为 DD/MM/YYYY HH:MM
    """
    if not start_date and not end_date:
        return announcements

    try:
        from_dt = datetime.strptime(start_date, "%Y%m%d").date() if start_date else None
        to_dt = datetime.strptime(end_date, "%Y%m%d").date() if end_date else None
    except Exception:
        return announcements

    filtered = []
    for ann in announcements:
        dt = _parse_api_date(ann.get("date_time", ""))
        if dt is None:
            filtered.append(ann)
            continue
        if from_dt and dt < from_dt:
            continue
        if to_dt and dt > to_dt:
            continue
        filtered.append(ann)
    return filtered


def _format_announcement(ann: Dict, index: int, lang: str = "E") -> str:
    """将单条公告记录格式化为 Markdown 行"""
    title = ann.get("title", "未知标题").strip() \
        if lang == "C" else ann.get("title", "Unknown")
    title = title.replace("&#x3b;", ";").replace("&amp;", "&").strip()

    date = ann.get("date_time", "未知时间")
    pdf_url = ann.get("pdf_url", "")
    file_info = ann.get("file_info", "")

    lines = [
        f"{index}. **{title}**",
        f"   - [{ann.get('stock_code', 'N/A')}]({ann.get('stock_name', '')}) | "
        f"{date} | {file_info}",
    ]
    if pdf_url:
        lines.append(f"   - [下载 PDF]({pdf_url})")
    else:
        lines.append(f"   - ⚠️ 无 PDF 直链")

    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# 通用公告查询
# ─────────────────────────────────────────────────────────────────────────────

def search_hkex_announcements(
    stock_code: str = "",
    keywords: List[str] = None,
    target_year: int = None,
    category: str = "all",
    days_back: int = 180,
    page_size: int = 20,
    lang: str = "E",
) -> str:
    """
    【主入口 · 通用公告查询】

    Args:
        stock_code:   港股代码（5位，如 "00175"、"00700"）
        keywords:      标题关键词列表，命中任一即保留
        target_year:  财报所属年度，未填则按 days_back 回溯
        category:     annual_report / interim_report / quarterly_report / all（默认all）
        days_back:    无 target_year 时的回溯天数，默认 180
        page_size:    最多返回条数，默认 20（防 token 超载）
        lang:         E=英文 / C=中文，默认英文

    Returns:
        Markdown 格式化字符串，包含标题、时间、PDF 直链

    Example:
        search_hkex_announcements(stock_code="00700", target_year=2024, category="annual_report")
    """
    try:
        dl = HkexNewsDownloader()

        # ── stockId 解析 ──
        stock_id = ""
        if stock_code:
            stock_id = dl.get_stock_id(stock_code) or ""

        # ── 日期窗格 ──
        doc_type = dl.doc_types.get(category, "") if category != "all" else ""
        start_date, end_date = smart_date_calculator(
            target_year=target_year,
            days_back=days_back,
            category=category,
        )

        # ── 关键词 ──
        title_kw = " ".join(keywords) if keywords else ""

        # ── 查询策略 ──
        # 披露易 API 有两个已知 bug：
        #   A. stockId 对部分股票失效 → 用 title=股票代码 兜底
        #   B. fromDate/toDate 过滤不可靠 → 客户端二次过滤
        #
        # 策略1: stockId 精确过滤（rowRange 拉大，做客户端过滤）
        all_anns = []
        total = 0

        if stock_id:
            anns, total = dl.query_announcements(
                stock_code=stock_code,
                stock_id=stock_id,
                start_date=start_date,
                end_date=end_date,
                document_type=doc_type,
                title_keyword=title_kw,
                lang=lang,
            )
            # 客户端日期过滤
            anns = _client_filter_by_date(anns, start_date, end_date)
            all_anns.extend(anns)

        # 策略2: stockId 失效时，title=股票代码 关键词搜索
        #   （不带日期限制，拉全量后再过滤）
        if not all_anns and stock_code:
            anns, total = dl.query_announcements(
                stock_code=stock_code,
                stock_id="",
                start_date="",
                end_date="",
                document_type=doc_type,
                title_keyword=stock_code,
                lang=lang,
            )
            # 不做日期过滤，直接展示全量（API 日期过滤不可靠）
            all_anns.extend(anns)

        if not all_anns:
            hint = ""
            if stock_code and not stock_id:
                hint = "\n\n> 💡 提示：stockId 未找到，请确认股票代码是否正确（5位港股代码）。"
            return (
                f"在 {start_date} ～ {end_date} 期间，"
                f"未查询到股票 **{stock_code or '全部'}** 的公告记录。"
                f"{hint}"
            )

        # 按日期倒序
        def sort_key(ann):
            dt = _parse_api_date(ann.get("date_time", ""))
            return dt or date(1970, 1, 1)
        all_anns.sort(key=sort_key, reverse=True)

        # 去重
        seen = set()
        deduped = []
        for ann in all_anns:
            key = (ann.get("stock_code"), ann.get("title"), ann.get("date_time"))
            if key not in seen:
                seen.add(key)
                deduped.append(ann)
        all_anns = deduped

        # ── 格式化输出 ──
        info = dl.get_stock_info(stock_code)
        stock_name = info.get("name_cn", stock_code) if info else (stock_code or "全部股票")

        # 按日期倒序
        def sort_key(ann):
            dt = _parse_api_date(ann.get("date_time", ""))
            return dt or date(1970, 1, 1)
        all_anns.sort(key=sort_key, reverse=True)

        # 去重（同一天同一标题只留一条）
        seen = set()
        deduped = []
        for ann in all_anns:
            key = (ann.get("stock_code"), ann.get("title"), ann.get("date_time"))
            if key not in seen:
                seen.add(key)
                deduped.append(ann)
        all_anns = deduped

        # ── 格式化输出 ──
        stock_name = dl.get_stock_info(stock_code).get("name", stock_code) \
            if stock_code else "全部股票"
        doc_label = dl.doc_type_labels.get(doc_type, category) if doc_type else "全部类型"

        result_md = (
            f"### 📋 {stock_name}（{stock_code or 'N/A'}）查询结果\n"
            f"> 关键词: {title_kw or '全部'} | 类型: {doc_label} | "
            f"共 {len(all_anns)} 条\n\n"
        )
        for i, ann in enumerate(all_anns[:page_size], 1):
            result_md += _format_announcement(ann, i, lang) + "\n\n"

        if len(all_anns) > page_size:
            result_md += f"_还有 {len(all_anns) - page_size} 条记录未显示，请缩小范围或增加 page_size。_"

        return result_md

    except Exception as e:
        return f"❌ 查询出错: {str(e)}"


# ─────────────────────────────────────────────────────────────────────────────
# 批量年报查询
# ─────────────────────────────────────────────────────────────────────────────

def search_annual_reports_series(
    stock_code: str,
    start_year: int = None,
    end_year: int = None,
    lang: str = "E",
) -> str:
    """
    【批量年报查询 · 核心功能】

    一次性查询指定股票近 N 年年报，自动按年度逐年切窗格（每年 1-6 月），
    自动过滤非年报条目（股权变更、关联交易等）。

    Args:
        stock_code:  港股代码（5位）
        start_year:  查询起点年度（财报所属年度），默认 5 年前
        end_year:    查询终点年度，默认去年
        lang:        E=英文 / C=中文

    Returns:
        Markdown 格式年报列表（标题、时间、PDF 直链）
    """
    try:
        dl = HkexNewsDownloader()
        stock_id = dl.get_stock_id(stock_code) or ""

        now = datetime.now()
        if start_year is None:
            start_year = now.year - 5
        if end_year is None:
            end_year = now.year - 1

        # 年报判定：
        # 中文版标题中通常含 "年報"、"年度"、"財務報表" 等
        # （港股年报实际上架分类为 "財務報表/環境、社會及管治資料"）
        annual_kws_cn = ["年報", "年度", "財務報表", "年結"]
        annual_kws_en = ["annual report", "annual results", "annual report and accounts"]
        exclude_kws = ["summary", "摘要"]

        all_reports: List[Dict] = []

        for year in range(start_year, end_year + 1):
            # 财报年度为 year，则在 year+1 年 1-6 月披露
            s_date = f"{year + 1}0101"
            e_date = f"{year + 1}0630"

            anns, total = dl.query_announcements(
                stock_code=stock_code,
                stock_id=stock_id,
                start_date=s_date,
                end_date=e_date,
                document_type="001",
                lang=lang,
            )
            # 客户端日期过滤
            anns = _client_filter_by_date(anns, s_date, e_date)

            for ann in anns:
                title = ann.get("title", "").lower()
                if any(kw.lower() in title for kw in exclude_kws):
                    continue
                if any(kw.lower() in title for kw in annual_kws_cn + annual_kws_en):
                    all_reports.append(ann)

            time.sleep(1)

        if not all_reports:
            info = dl.get_stock_info(stock_code)
            name = info.get("name_cn", stock_code) if info else stock_code
            return (
                f"未找到 **{stock_code}**（{name}）"
                f"\n{start_year}-{end_year} 年度的年报记录。"
            )

        # 去重 + 排序
        seen = set()
        deduped = []
        for ann in all_reports:
            key = (ann.get("stock_code"), ann.get("title"), ann.get("date_time"))
            if key not in seen:
                seen.add(key)
                deduped.append(ann)

        deduped.sort(
            key=lambda a: _parse_api_date(a.get("date_time", "")) or date(1970, 1, 1),
            reverse=True
        )

        stock_name = dl.get_stock_info(stock_code).get("name", stock_code)
        result_md = (
            f"### 📊 {stock_name}（{stock_code}）年度年报\n"
            f"> 查询范围: {start_year}年度 ～ {end_year}年度 | "
            f"共 {len(deduped)} 份\n\n"
        )
        for i, ann in enumerate(deduped, 1):
            result_md += _format_announcement(ann, i, lang) + "\n\n"

        return result_md

    except Exception as e:
        return f"❌ 批量年报查询出错: {str(e)}"


# ─────────────────────────────────────────────────────────────────────────────
# PDF 下载辅助
# ─────────────────────────────────────────────────────────────────────────────

def download_reports(
    announcements: List[Dict],
    save_dir: str,
    stock_code: str = "",
    skip_existing: bool = True,
) -> List[str]:
    """批量下载公告 PDF"""
    dl = HkexNewsDownloader(download_dir=save_dir)
    return dl.download_reports(announcements, stock_code, skip_existing)


# ─────────────────────────────────────────────────────────────────────────────
# 股票搜索辅助
# ─────────────────────────────────────────────────────────────────────────────

def lookup_stock(keyword: str) -> str:
    """
    根据关键词搜索港股（代码或名称）

    Example:
        lookup_stock("腾讯")   → 00700 TENCENT
        lookup_stock("00700") → 00700 TENCENT
    """
    try:
        dl = HkexNewsDownloader()
        results = dl.search_stock(keyword)
        if not results:
            return f"未找到匹配「{keyword}」的港股。"

        lines = [f"### 🔍 港股搜索: 「{keyword}」\n"]
        for r in results:
            sid = r.get("stockId", "N/A")
            code = r.get("stock_code", "N/A")
            name = r.get("name_cn", "N/A")
            lines.append(f"- **{code}** {name}  (`stockId={sid}`)")

        return "\n".join(lines)
    except Exception as e:
        return f"❌ 搜索出错: {str(e)}"
