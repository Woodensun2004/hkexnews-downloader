---
name: hkexnews-downloader
description: 用于查询港交所披露易（HKEXnews）上市公司的公告元数据及 PDF 下载链接。支持按股票代码/名称搜索公告，限定年份/报告类型（年报/半年报/季报），或按关键词过滤。当用户提及「查港股公告」「下港股年报」「披露易」「hkex」「港股年报下载」等时触发。返回格式化公告列表（标题、时间、PDF 直链）。
---

# 披露易公告获取工具 (HKEXnews Downloader Skill)

## 1. 项目概述

通过直接对接披露易（HKEXnews）底层 POST 接口，实现港股公告检索与 PDF 直链获取。

本项目包含三个核心文件：

| 文件 | 职责 |
|------|------|
| `hkexnews_downloader.py` | 底层引擎：股票字典加载、POST 搜索、HTML 解析、PDF 下载 |
| `skill_wrapper.py` | AI Agent 包装器：意图路由、日期窗格、批量查询、输出格式化 |
| `SKILL.md` | 本文档 |

---

## 2. 核心能力

### 2.1 全市场覆盖
覆盖港交所主板（SEHK）+ 创业板（GEM）全部 ~18,000 只股票。

### 2.2 精准日期窗格（财报披露窗口）

| 报告类型 | 查询时间窗口 | 说明 |
|---------|------------|------|
| 年报 | 次年 1月 ~ 6月 | 用户说"查XX公司2024年报" → 搜 2025-01-01~2025-06-30 |
| 半年报 | 当年 7月 ~ 10月 | 用户说"查半年报" → 搜 当年7-10月 |
| 季报 | 当年 4月 ~ 11月 | 用户说"查季报" → 搜 当年4-11月 |
| 兜底 | 回溯 180 天 | 未指定类型时默认 |

**注意**：港股年报实际上架分类为「財務報表/環境、社會及管治資料」，标题含"年報"、"年度"、"財務報表"等字样。

### 2.3 股票代码智能识别
可用**股票代码**、**英文名称**或**繁体中文名称**搜索股票 ID，无需硬编码。

> ⚠️ 简繁差异：系统使用繁体中文库，搜索"腾讯"（简体）无法匹配"騰訊控股"（繁体）。建议用英文名或股票代码搜索。

### 2.4 批量年报查询
一次指令查询某公司近 N 年年报，自动按年度逐年切窗格，**无需 LLM 手动循环调用**。

---

## 3. 工具函数详解

### 3.1 `search_hkex_announcements()` — 通用公告查询

```
参数:
  stock_code   (str)  可选  港股代码（5位，如 "00175"、"00700"）
  keywords     (list) 可选  标题关键词列表
  target_year  (int)  可选  财报所属年度，未填则按 days_back 回溯
  category     (str)  可选  annual_report / interim_report / quarterly_report / all（默认all）
  days_back    (int)  可选  无 target_year 时回溯天数，默认180
  page_size    (int)  可选  最多返回条数，默认20（防 token 超载）
  lang         (str)  可选  ZH=中文 / EN=英文，默认英文

返回: Markdown 字符串（标题、发布时间、PDF 直链）
```

```python
from skill_wrapper import search_hkex_announcements

# 查腾讯近30天公告
search_hkex_announcements(stock_code="00700", days_back=30, lang="ZH")

# 查吉利汽车2024年报
search_hkex_announcements(stock_code="00175", target_year=2024, category="annual_report")
```

---

### 3.2 `search_annual_reports_series()` — 批量年报查询 ⭐核心功能

```
参数:
  stock_code   (str)  必填  港股代码（5位）
  start_year   (int)  可选  查询起点年度，默认5年前
  end_year     (int)  可选  查询终点年度，默认去年
  lang         (str)  可选  ZH=中文 / EN=英文

返回: Markdown 格式年报列表
```

```python
from skill_wrapper import search_annual_reports_series

# 查腾讯 2020-2024 年年报
search_annual_reports_series(stock_code="00700", start_year=2020, end_year=2024)
```

---

### 3.3 `lookup_stock()` — 股票代码查询

```python
lookup_stock("腾讯")      # → 00700 騰訊控股（繁体）
lookup_stock("TENCENT")  # → 00700 騰訊控股
lookup_stock("00700")    # → 00700 騰訊控股
```

---

### 3.4 `download_reports()` — PDF 批量下载

```python
from skill_wrapper import download_reports

paths = download_reports(
    announcements=anns,
    save_dir="./downloads",
    stock_code="00700",
    company_name="騰訊控股",   # 可选，加在文件名前缀
)
```

**文件命名规则：**
```
{公司名称}_[{财报年度}年度]_{公告标题}.pdf
```

示例：
```
騰訊控股_[2024年度]_2024年年報.pdf
騰訊控股_[2024年度]_2024環境、社會及管治報告.pdf
騰訊控股_[2024年度]_截至二零二四年十二月三十一日止年度之末期股息.pdf
```

规则说明：
- `{公司名称}` 来自股票字典中的繁体中文名（如无指定公司名称则不加此前缀）
- `{财报年度}` 为发布年度（如 2024年度年报在 2025年发布）
- `{公告标题}` 取自披露易 API 的 `TITLE` 字段
- 文件名中的特殊字符（`\ / : * ? " < > |`）和换行符全部替换为 `_`
- PDF 子目录按股票代码命名：`{save_dir}/{stock_code}/`

---

## 4. 技术架构

```
用户指令（自然语言）
    │
    ▼
skill_wrapper.py（上层包装）
    • 日期窗格计算（YYYYMMDD 格式）
    • 年报关键词过滤（中文：年報/年度/財務報表；英文：annual report）
    • Markdown 格式化输出
    │
    ▼
hkexnews_downloader.py（底层引擎）
    │
    ├── 股票字典加载（activestock_sehk_e.json + activestock_sehk_c.json）
    │       字段映射: i→stockId, c→code, n→名称
    │
    ├── 公告搜索（POST /search/titlesearch.xhtml）
    │       POST form: lang=ZH, stockId=7609, from=20250101, to=20250630
    │
    ├── HTML 解析（regex）
    │       tr → td.release-time / td.stock-short-code / .headline / .doc-link
    │
    └── PDF 下载（GET file_link）
```

### 4.1 核心接口

| 功能 | URL | 类型 |
|------|-----|------|
| 股票字典（英文） | `GET /ncms/script/eds/activestock_sehk_e.json` | JSON |
| 股票字典（繁体） | `GET /ncms/script/eds/activestock_sehk_c.json` | JSON |
| 公告搜索 | `POST /search/titlesearch.xhtml` | HTML |
| PDF 直链 | `https://www1.hkexnews.hk{file_link}` | PDF |

### 4.2 搜索 POST 参数

| 字段 | 说明 |
|------|------|
| `lang` | ZH=中文 / EN=英文 |
| `stockId` | 内部股票 ID（**不是**股票代码） |
| `from` / `to` | 日期范围，**YYYYMMDD 格式（无横杠）** |
| `documentType` | -1=全部，001=年报，002=中报，003=季报 |
| `MB-Daterange` | 0（固定传0） |
| `title` | 标题关键词 |

---

## 5. 已知限制

1. **API 最多返回 100 条结果**（硬限制），超出需另开策略
2. **documentType 过滤不稳定**，以标题关键词过滤为主
3. **简繁差异**：搜索"腾讯"（简体）无法匹配"騰訊控股"（繁体），建议用英文名或股票代码搜索
4. **中文名称需繁体**：系统使用繁体中文股票库

---

## 6. 环境依赖

```bash
pip install requests pandas
# beautifulsoup4 非必须（使用纯 regex HTML 解析）
```
